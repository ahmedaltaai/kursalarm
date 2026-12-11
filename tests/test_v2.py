"""Acceptance tests for v2 (docs/plan-v2.md): live ticks, repeat, moves, indicators, notes,
pause, invites and users. Numbers in test names refer to the plan's criteria."""

import asyncio
import time
from pathlib import Path

import pytest

from kursalarm.parse import ParseError, parse_alarm, parse_duration
from kursalarm.store import INVITE_TTL

from .fakes import ADMIN, FRIEND, add_friend, make_service

BTC = ("bybit", "BTC/USDT")
EX = ("bybit", "kraken")


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


# --- parsing ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "kind", "direction", "threshold", "period", "tf", "window"),
    [
        ("BTC/USDT ueber 100000", "price", "above", 100000, None, None, None),
        ("BTC/USDT unter ma200 4h", "ma", "below", 0, 200, "4h", None),
        ("BTC/USDT unter ma 200", "ma", "below", 0, 200, "1h", None),
        ("BTC/USDT ueber ema50 15m", "ema", "above", 0, 50, "15m", None),
        ("BTC/USDT rsi 1h unter 30", "rsi", "below", 30, 14, "1h", None),
        ("BTC/USDT rsi7 4h ueber 70", "rsi", "above", 70, 7, "4h", None),
        ("BTC/USDT minus 5% 1h", "move", "below", -5, None, None, 60),
        ("BTC/USDT plus 2,5 % 24h", "move", "above", 2.5, None, None, 1440),
        ("BTC/USDT minus 3%", "move", "below", -3, None, None, 60),
    ],
)
def test_parse_kinds(
    args: str,
    kind: str,
    direction: str,
    threshold: float,
    period: int | None,
    tf: str | None,
    window: int | None,
) -> None:
    s = parse_alarm(args.split(), EX, "bybit")
    assert (s.kind, s.direction, s.threshold, s.period, s.timeframe, s.window_min) == (
        kind,
        direction,
        threshold,
        period,
        tf,
        window,
    )


def test_parse_options_anywhere_after_pair() -> None:
    s = parse_alarm("btcusdt unter 90000 kraken wiederholen # Nachkaufen? Ja".split(), EX, "bybit")
    assert s.exchange == "kraken" and s.repeat and s.note == "Nachkaufen? Ja"


@pytest.mark.parametrize(
    "args",
    [
        "BTC/USDT rsi 1h unter 130",
        "BTC/USDT ueber ma1",
        "BTC/USDT minus 5% 2h",
        "BTC/USDT minus 95%",
        "BTC/USDT ueber 100000 4h",
        "BTC/USDT seitwärts",
    ],
)
def test_parse_refuses(args: str) -> None:
    with pytest.raises(ParseError):
        parse_alarm(args.split(), EX, "bybit")


def test_parse_duration() -> None:
    assert parse_duration(["2h"]) == 7200 and parse_duration(["30m"]) == 1800
    for bad in (["1m"], ["8d"], ["bald"], []):
        with pytest.raises(ParseError):
            parse_duration(bad)


# --- 1: live ticks catch spikes --------------------------------------------------------------


def test_1_spike_on_live_tick_fires_even_if_it_reverses(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    run(svc.on_tick("bybit", "BTC/USDT", 100050.0))  # a wick, seconds long
    run(svc.on_tick("bybit", "BTC/USDT", 99000.0))
    source.prices[BTC] = 99000.0  # the minute round never sees it
    run(svc.check_round())
    assert len(outbox.sent) == 1 and "100.050" in outbox.texts()[0]


# --- 8: two ticks at once send one message -------------------------------------------------


def test_8_concurrent_ticks_send_once(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))

    async def two_ticks() -> None:
        await asyncio.gather(
            svc.on_tick("bybit", "BTC/USDT", 100100.0),
            svc.on_tick("bybit", "BTC/USDT", 100200.0),
        )

    run(two_ticks())
    assert len(outbox.sent) == 1


# --- 2: repeating alarms -------------------------------------------------------------------


def test_2_repeat_fires_rearms_and_fires_again(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    svc.cooldown_s = 0
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000", "wiederholen"]))
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    run(svc.on_tick("bybit", "BTC/USDT", 101000.0))  # still above: silent
    assert len(outbox.sent) == 1 and "wiederholt sich" in outbox.texts()[0]
    source.prices[BTC] = 99800.0  # back, but less than 0.5 %
    run(svc.check_round())
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    assert len(outbox.sent) == 1
    source.prices[BTC] = 99000.0  # back by 1 %: re-armed
    run(svc.check_round())
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    assert len(outbox.sent) == 2
    assert outbox.sent[1][2] == (1, 2)  # buttons carry the second firing
    assert len(svc.store.active_alarms()) == 1  # still active


def test_2_repeat_respects_cooldown(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    svc.cooldown_s = 3600
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000", "wdh"]))
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    source.prices[BTC] = 90000.0
    run(svc.check_round())  # far back, but the cooldown is not over
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    assert len(outbox.sent) == 1


# --- 3: percentage moves -------------------------------------------------------------------


def test_3_move_fires_on_drop_within_window(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 100000.0})
    source.closes[("bybit", "BTC/USDT", "1m")] = [100000.0] * 63
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "minus", "5%", "1h"]))
    assert reply.startswith("Alarm 1 steht: BTC/USDT minus 5 % in 1h")
    run(svc.on_tick("bybit", "BTC/USDT", 96000.0))  # -4 %
    assert outbox.sent == []
    run(svc.on_tick("bybit", "BTC/USDT", 94900.0))  # -5.1 %
    assert len(outbox.sent) == 1 and "−5,1 % in 1h" in outbox.texts()[0]


def test_3_move_refused_when_already_down(tmp_path: Path) -> None:
    svc, source, _ = make_service(tmp_path, {BTC: 94000.0})
    source.closes[("bybit", "BTC/USDT", "1m")] = [100000.0] * 62 + [94000.0]
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "minus", "5%", "1h"]))
    assert "schon erfüllt" in reply and "−6 %" in reply


# --- 4: indicators -------------------------------------------------------------------------


def test_4_ma_cross_fires_on_tick(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 105.0})
    source.closes[("bybit", "BTC/USDT", "4h")] = [100.0] * 210 + [105.0]
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "unter", "ma200", "4h"]))
    assert "MA200 bei 100" in reply
    run(svc.check_round())  # loads candles for the tick path
    run(svc.on_tick("bybit", "BTC/USDT", 99.0))
    assert len(outbox.sent) == 1 and "MA200 (4h)" in outbox.texts()[0]


def test_4_rsi_fires_in_minute_round(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 100.0})
    rising = [100.0 + i for i in range(150)]
    source.closes[("bybit", "BTC/USDT", "1h")] = rising
    source.prices[BTC] = rising[-1]
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "rsi", "1h", "unter", "30"]))
    assert reply.startswith("Alarm 1 steht: BTC/USDT RSI14 (1h) unter 30")
    run(svc.on_tick("bybit", "BTC/USDT", 50.0))  # RSI is never checked on ticks
    assert outbox.sent == []
    falling = rising + [rising[-1] - 3 * i for i in range(1, 30)]
    source.closes[("bybit", "BTC/USDT", "1h")] = falling
    source.prices[BTC] = falling[-1]
    run(svc.check_round())
    assert len(outbox.sent) == 1 and "RSI14 bei" in outbox.texts()[0]


def test_4_rsi_watched_pairs_exclude_rsi_only(tmp_path: Path) -> None:
    svc, source, _ = make_service(tmp_path, {BTC: 100.0})
    source.closes[("bybit", "BTC/USDT", "1h")] = [100.0 + i for i in range(150)]
    source.prices[BTC] = 249.0
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "rsi", "unter", "30"]))
    assert svc.store.watched_pairs() == set()  # no WebSocket needed for RSI only


# --- 5: notes ------------------------------------------------------------------------------


def test_5_note_in_list_and_message_and_editable(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, "BTC/USDT ueber 100000 # Gewinne mitnehmen".split()))
    assert "📝 Gewinne mitnehmen" in svc.cmd_list(ADMIN)
    assert svc.cmd_note(ADMIN, ["1", "Stop", "nachziehen"]) == "Notiz bei Alarm 1 gespeichert."
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    assert "📝 Stop nachziehen" in outbox.texts()[0]


# --- 6: pause ------------------------------------------------------------------------------


def test_6_pause_holds_and_delivers_after(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    assert svc.cmd_pause(ADMIN, ["2h"]).startswith("Pause bis")
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    run(svc.check_round())
    assert outbox.sent == []
    assert "⏳" in svc.cmd_list(ADMIN)
    reply = run(svc.cmd_resume(ADMIN))
    assert "1 gehaltener Alarm kam" in reply
    assert len(outbox.sent) == 1 and "Ausgelöst um" in outbox.texts()[0]
    assert svc.store.active_alarms() == []


def test_6_pause_ends_by_itself(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    svc.store.set_pause(ADMIN, time.time() + 3600)
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    svc.store.set_pause(ADMIN, time.time() - 1)  # the pause ran out
    run(svc.check_round())
    assert len(outbox.sent) == 1


# --- 7: invites and users ------------------------------------------------------------------


def test_7_invite_join_and_separate_alarms(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(add_friend(svc))
    assert svc.member(FRIEND) is not None
    assert any("Max ist über deine Einladung" in t for t in outbox.texts(ADMIN))
    run(svc.cmd_alarm(FRIEND, ["BTC/USDT", "ueber", "100000"]))
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "120000"]))
    assert "120.000" not in svc.cmd_list(FRIEND)
    assert svc.cmd_delete(FRIEND, ["2"]).startswith("Alarm 2 ist nicht aktiv")  # not theirs
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    assert len(outbox.texts(FRIEND)) == 1 and not any("🔔" in t for t in outbox.texts(ADMIN))


def test_7_invite_code_is_single_use(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    code = svc.cmd_invite(ADMIN).split("start=")[1].split()[0]
    assert run(svc.join(FRIEND, "Max", code)) is not None and svc.member(FRIEND)
    reply = run(svc.join(3000, "Eve", code))
    assert reply is not None and "ungültig" in reply and svc.member(3000) is None


def test_7_invite_expires(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    code = svc.cmd_invite(ADMIN).split("start=")[1].split()[0]
    svc.store.db.execute(
        "UPDATE invites SET created_at = ? WHERE code = ?", (time.time() - INVITE_TTL - 1, code)
    )
    run(svc.join(FRIEND, "Max", code))
    assert svc.member(FRIEND) is None


def test_7_strangers_get_nothing(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    assert run(svc.join(3000, "Eve", "")) is None
    assert svc.member(3000) is None


def test_7_only_admin_invites_and_removes(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(add_friend(svc))
    assert svc.cmd_invite(FRIEND).startswith("Einladen kann nur")
    run(svc.cmd_alarm(FRIEND, ["BTC/USDT", "ueber", "100000"]))
    assert "2: Max · 1 Alarm" in svc.cmd_users(ADMIN)
    assert run(svc.cmd_remove(ADMIN, ["1"])) == "Den Admin kann ich nicht entfernen."
    assert run(svc.cmd_remove(ADMIN, ["2"])) == "Max entfernt, 1 Alarm gelöscht."
    assert svc.member(FRIEND) is None and svc.store.active_alarms() == []
    assert "entfernt" in outbox.texts(FRIEND)[-1]


def test_7_alarm_limit_per_user(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    svc.max_alarms = 2
    for mark in ("100000", "110000"):
        run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", mark]))
    assert "schon 2 aktive Alarme" in run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "120000"]))


def test_outage_notice_reaches_users_on_that_exchange(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(add_friend(svc))
    run(svc.cmd_alarm(FRIEND, ["BTC/USDT", "ueber", "100000"]))
    source.down.add("bybit")
    for _ in range(3):
        run(svc.check_round())
    assert any("Bybit antwortet seit" in t for t in outbox.texts(FRIEND))
    assert any("Bybit antwortet seit" in t for t in outbox.texts(ADMIN))
