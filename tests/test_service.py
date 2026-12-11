"""The service end to end, with a fake exchange. test_core_flow is the one that must not break."""

import asyncio
from pathlib import Path

import pytest

from kursalarm.service import FAIL_NOTIFY_AFTER
from kursalarm.store import Store, TransitionError

from .fakes import ADMIN, make_service

BTC = ("bybit", "BTC/USDT")


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_core_flow_alarm_fires_exactly_once(tmp_path: Path) -> None:
    """MUST NOT BREAK: set an alarm, the price crosses, one message arrives, then silence."""
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000", "bybit"]))
    assert reply.startswith("Alarm 1 steht")

    run(svc.check_round())
    assert outbox.sent == []  # not crossed yet

    source.prices[BTC] = 100500.0
    run(svc.check_round())
    assert len(outbox.sent) == 1
    chat, text, buttons = outbox.sent[0]
    assert chat == ADMIN and "BTC/USDT über 100.000 · Bybit" in text and buttons == (1, 1)

    run(svc.check_round())  # still above: no second message
    source.prices[BTC] = 90000.0
    run(svc.check_round())
    source.prices[BTC] = 101000.0
    run(svc.check_round())  # crosses again: the alarm is done, still no message
    assert len(outbox.sent) == 1
    assert svc.store.active_alarms() == []


def test_failed_send_keeps_alarm_and_retries_next_round(tmp_path: Path) -> None:
    """Regression: the alarm was marked fired before sending, so a Telegram outage lost it."""
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    source.prices[BTC] = 100500.0
    outbox.fail = True
    run(svc.check_round())  # must not raise; the message could not go out
    assert len(svc.store.active_alarms()) == 1
    outbox.fail = False
    run(svc.check_round())  # Telegram is back: the alarm arrives now, once
    assert len(outbox.sent) == 1 and svc.store.active_alarms() == []
    failed = svc.store.db.execute("SELECT COUNT(*) FROM events WHERE kind = 'send_failed'")
    assert failed.fetchone()[0] == 1


def test_alarm_deleted_during_round_does_not_break_the_round(tmp_path: Path) -> None:
    """Regression: /loeschen while the round waited on the exchange raised TransitionError."""
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0, ("bybit", "ETH/USDT"): 3000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    run(svc.cmd_alarm(ADMIN, ["ETH/USDT", "ueber", "3100"]))
    source.prices[BTC] = 100500.0
    source.prices[("bybit", "ETH/USDT")] = 3050.0
    source.on_fetch = lambda: svc.store.delete(1)  # the friend deletes alarm 1 mid-round
    run(svc.check_round())
    assert outbox.sent == []  # deleted alarm stays silent
    alarm = svc.store.active_alarms()[0]
    assert alarm.id == 2 and alarm.last_value == 3050.0  # the rest of the round was saved


def test_alarms_survive_restart(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "unter", "90000"]))
    svc.store.close()
    again = Store(str(tmp_path / "test.db"))
    assert [a.threshold for a in again.active_alarms()] == [90000.0]


def test_refuses_mark_already_passed(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "90000"]))
    assert "schon erfüllt" in reply and "95.000" in reply
    assert svc.store.active_alarms() == []


def test_unknown_symbol_suggests_similar(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {("kraken", "BTC/USD"): 95000.0})
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDX", "ueber", "100000", "kraken"]))
    assert "gibt es auf Kraken nicht" in reply and "BTC/USD" in reply


def test_list_and_delete(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    assert "1: BTC/USDT über 100.000 · Bybit" in svc.cmd_list(ADMIN)
    assert svc.cmd_delete(ADMIN, ["1"]) == "Alarm 1 gelöscht."
    assert svc.cmd_delete(ADMIN, ["1"]).startswith("Alarm 1 ist nicht aktiv")
    assert svc.cmd_list(ADMIN).startswith("Keine aktiven Alarme")


def test_fired_alarm_cannot_be_deleted_or_refired(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    alarm = svc.store.active_alarms()[0]
    svc.store.mark_delivered(alarm, 0)
    with pytest.raises(TransitionError):
        svc.store.mark_delivered(alarm, 0)
    with pytest.raises(TransitionError):
        svc.store.delete(1)


def test_exchange_down_notifies_once_then_recovery(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    source.down.add("bybit")
    for _ in range(FAIL_NOTIFY_AFTER + 5):
        run(svc.check_round())
    assert sum("antwortet seit" in t for t in outbox.texts()) == 1
    source.down.clear()
    run(svc.check_round())
    assert outbox.texts()[-1].startswith("Bybit antwortet wieder")
    n = svc.store.db.execute("SELECT COUNT(*) FROM checks WHERE errors > 0").fetchone()[0]
    assert n == FAIL_NOTIFY_AFTER + 5  # every round was recorded, failed ones included


def test_canary_detects_disagreeing_exchanges(tmp_path: Path) -> None:
    svc, source, _ = make_service(tmp_path, {BTC: 95000.0, ("kraken", "BTC/USDT"): 95100.0})
    assert run(svc.canary())[0] is True
    source.prices[("kraken", "BTC/USDT")] = 80000.0
    ok, detail = run(svc.canary())
    assert ok is False and "weichen" in detail


def test_canary_detects_missing_price(tmp_path: Path) -> None:
    svc, source, _ = make_service(tmp_path, {BTC: 95000.0, ("kraken", "BTC/USDT"): 95000.0})
    source.down.add("kraken")
    ok, detail = run(svc.canary())
    assert ok is False and "Kraken liefert keinen Kurs" in detail


def test_heartbeat_reports_counts(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0, ("kraken", "BTC/USDT"): 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    run(svc.check_round())
    text = run(svc.heartbeat())
    assert text.startswith("Läuft. 1 aktiver Alarm von 1 Nutzer, 0 ausgelöst")
    assert "1 Prüfung, 0 davon mit Fehlern" in text


def test_feedback_is_recorded(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    svc.feedback(ADMIN, 1, 1, "noise")
    assert svc.store.db.execute("SELECT label FROM feedback").fetchone()[0] == "noise"
