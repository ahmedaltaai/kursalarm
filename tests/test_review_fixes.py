"""Regression tests for the code-review findings of 11.12.2026. Each one failed before its fix."""

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from kursalarm.config import load
from kursalarm.parse import ParseError, parse_alarm, parse_number
from kursalarm.prices import CcxtSource
from kursalarm.service import FAIL_NOTIFY_AFTER

from .fakes import ADMIN, make_service

BTC = ("bybit", "BTC/USDT")
XYZ = ("bybit", "XYZ/USDT")


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_one_broken_symbol_is_not_an_exchange_outage(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0, XYZ: 1.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    run(svc.cmd_alarm(ADMIN, ["XYZ/USDT", "ueber", "2"]))
    del source.prices[XYZ]  # delisted: BadSymbol from now on, BTC still fine
    for _ in range(FAIL_NOTIFY_AFTER + 2):
        run(svc.check_round())
    texts = outbox.texts()
    assert not any("Bybit antwortet seit" in t for t in texts)
    assert sum("XYZ/USDT auf Bybit liefert seit" in t for t in texts) == 1


def test_telegram_down_during_outage_notice_keeps_round_and_retries(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0, ("kraken", "ETH/USD"): 3000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    run(svc.cmd_alarm(ADMIN, ["ETH/USD", "ueber", "3100", "kraken"]))
    source.down.add("bybit")
    for _ in range(FAIL_NOTIFY_AFTER - 1):
        run(svc.check_round())
    outbox.fail = True
    source.prices[("kraken", "ETH/USD")] = 3050.0
    run(svc.check_round())  # the notice can't go out; must not abort the round
    kraken = [a for a in svc.store.active_alarms() if a.exchange == "kraken"][0]
    assert kraken.last_value == 3050.0
    outbox.fail = False
    run(svc.check_round())  # retried now
    assert sum("Bybit antwortet seit" in t for t in outbox.texts()) == 1


def test_crossing_survives_failed_send_even_if_price_returns(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    source.prices[BTC] = 100500.0
    outbox.fail = True
    run(svc.check_round())
    source.prices[BTC] = 99800.0  # back below before Telegram returns
    outbox.fail = False
    run(svc.check_round())
    assert len(outbox.sent) == 1
    assert "Kurs 100.500" in outbox.texts()[0] and "Ausgelöst um" in outbox.texts()[0]
    assert svc.store.active_alarms() == []


def test_unreachable_exchange_on_alarm_gets_a_reply(tmp_path: Path) -> None:
    svc, source, _ = make_service(tmp_path, {BTC: 95000.0})

    async def boom(exchange: str, symbol: str) -> bool:
        raise ConnectionError("timeout")

    source.symbol_exists = boom  # type: ignore[method-assign]
    reply = run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    assert "antwortet gerade nicht" in reply


@pytest.mark.parametrize("text", ["2.5.1", "1.00.000", "1.2.3,5", "1,2.5"])
def test_mistyped_grouping_is_refused(text: str) -> None:
    with pytest.raises(ParseError):
        parse_number(text)


def test_correct_grouping_still_works() -> None:
    assert parse_number("1.000.000,5") == 1000000.5
    assert parse_number("1,000,000.5") == 1000000.5


def test_default_exchange_not_in_list_gives_message_not_crash() -> None:
    with pytest.raises(ParseError):
        parse_alarm(["BTC/USDT", "ueber", "1"], ("bybit", "kraken"), "binance")


KNOWN = frozenset({"bybit", "kraken"})
ENV = {"TELEGRAM_TOKEN": "t", "CHAT_ID": "42"}


@pytest.mark.parametrize(
    "extra",
    [
        {"EXCHANGES": ""},
        {"EXCHANGES": "bybitt"},
        {"DEFAULT_EXCHANGE": "binance"},
        {"HEARTBEAT_HOUR": "24"},
        {"CHECK_SECONDS": "0"},
        {"TIMEZONE": "Mars/Base"},
        {"CHAT_ID": "abc"},
    ],
)
def test_bad_settings_stop_at_start(extra: dict[str, str]) -> None:
    with pytest.raises(SystemExit):
        load({**ENV, **extra}, KNOWN)


def test_default_exchange_with_trailing_space_is_accepted() -> None:
    assert load({**ENV, "DEFAULT_EXCHANGE": "kraken "}, KNOWN).default_exchange == "kraken"


class _FlakyClient:
    def __init__(self) -> None:
        self.markets: dict[str, Any] = {"BTC/USDT": {}}

    async def load_markets(self, reload: bool = False) -> None:
        raise ConnectionError("markets endpoint down")


def test_failed_markets_reload_keeps_old_markets() -> None:
    src = CcxtSource(())
    src.clients["bybit"] = _FlakyClient()
    src.loaded_at["bybit"] = time.time() - 2 * CcxtSource.MARKETS_MAX_AGE
    assert run(src.symbol_exists("bybit", "BTC/USDT")) is True


def test_double_tap_records_one_label(tmp_path: Path) -> None:
    svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    svc.feedback(ADMIN, 1, 1, "useful")
    svc.feedback(ADMIN, 1, 1, "noise")
    rows = svc.store.db.execute("SELECT label FROM feedback").fetchall()
    assert [r[0] for r in rows] == ["useful"]
