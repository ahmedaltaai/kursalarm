"""Regression tests for the v2 code review (11.12.2026). Each one failed before its fix."""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from kursalarm.parse import ParseError, parse_id
from kursalarm.store import Store

from .fakes import ADMIN, make_service

BTC = ("bybit", "BTC/USDT")
ETH = ("bybit", "ETH/USDT")


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_old_database_layout_stops_with_a_clear_message(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE alarms (id INTEGER PRIMARY KEY, exchange TEXT, symbol TEXT)")
    db.commit()
    db.close()
    with pytest.raises(SystemExit, match="older version"):
        Store(str(path))


def test_one_failing_candle_pair_does_not_block_the_others(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 100.0, ETH: 105.0})
    source.closes[("bybit", "ETH/USDT", "1h")] = [110.0] * 60 + [105.0]  # MA50 ≈ 110
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "rsi", "unter", "10"]))
    run(svc.cmd_alarm(ADMIN, ["ETH/USDT", "ueber", "ma50"]))
    original = source.candles

    async def broken(exchange: str, symbol: str, timeframe: str, limit: int) -> list[list[float]]:
        if symbol == "BTC/USDT":
            raise ConnectionError("candles down")
        return await original(exchange, symbol, timeframe, limit)

    source.candles = broken  # type: ignore[method-assign]
    # Fresh candles put MA50 near 90, so 99 is above it; with the stale MA (≈110) it is not.
    source.closes[("bybit", "ETH/USDT", "1h")] = [90.0] * 60 + [99.0]
    source.prices[ETH] = 99.0
    run(svc.check_round())  # BTC candles fail, ETH must still be refreshed and fire
    assert any("ETH/USDT über MA50" in t for t in outbox.texts())


def test_failed_move_reference_is_dropped_not_kept(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 100000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "minus", "5%", "1h"]))

    async def broken(exchange: str, symbol: str, timeframe: str, limit: int) -> list[list[float]]:
        raise ConnectionError("candles down")

    source.candles = broken  # type: ignore[method-assign]
    run(svc.check_round())
    assert ("bybit", "BTC/USDT", 60) not in svc.refs  # stale reference must not be used


def test_held_alarm_not_sent_twice_when_resume_races_round(tmp_path: Path) -> None:
    svc, source, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000", "wiederholen"]))
    svc.cmd_pause(ADMIN, ["2h"])
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))  # held

    async def scenario() -> None:
        in_fetch, go_on = asyncio.Event(), asyncio.Event()
        original = source.fetch

        async def slow_fetch(exchange: str, symbols: list[str]):  # type: ignore[no-untyped-def]
            in_fetch.set()
            await go_on.wait()  # the round waits on the network ...
            return await original(exchange, symbols)

        source.fetch = slow_fetch  # type: ignore[method-assign]
        round_task = asyncio.create_task(svc.check_round())
        await in_fetch.wait()
        await svc.cmd_resume(ADMIN)  # ... while /weiter delivers the held alarm completely
        go_on.set()
        await round_task  # the round still holds its old snapshot with the alarm pending

    run(scenario())
    assert sum("🔔" in t for t in outbox.texts()) == 1
    assert svc.store.active_alarms()[0].fire_count == 1


def test_resume_reports_only_delivered_alarms(tmp_path: Path) -> None:
    svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
    run(svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"]))
    svc.cmd_pause(ADMIN, ["2h"])
    run(svc.on_tick("bybit", "BTC/USDT", 100100.0))
    outbox.fail = True
    reply = run(svc.cmd_resume(ADMIN))
    assert "kam" not in reply and "später" in reply


@pytest.mark.parametrize("args", [["2", "3"], ["2", "x"]])
def test_delete_refuses_extra_arguments(args: list[str]) -> None:
    with pytest.raises(ParseError):
        parse_id(args)


def test_note_still_takes_text_after_the_number() -> None:
    assert parse_id(["2", "Stop", "nachziehen"], "/notiz 2 Text", rest_allowed=True) == 2
