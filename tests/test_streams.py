"""Stream supervisor: starts a task per watched pair, stops unwatched ones, counts ticks and errors."""

import asyncio
from pathlib import Path

from kursalarm.streams import Streams

from .fakes import ADMIN, FakeSource, make_service

BTC = ("bybit", "BTC/USDT")


class QueueSource(FakeSource):
    """watch() hands out prices from a queue; an Exception in the queue is raised."""

    def __init__(self) -> None:
        super().__init__({BTC: 95000.0})
        self.queue: asyncio.Queue[float | Exception] = asyncio.Queue()

    async def watch(self, exchange: str, symbol: str) -> float:
        item = await self.queue.get()
        if isinstance(item, Exception):
            raise item
        return item


def test_streams_start_tick_count_and_stop(tmp_path: Path) -> None:
    async def scenario() -> None:
        svc, _, outbox = make_service(tmp_path, {BTC: 95000.0})
        source = QueueSource()
        streams = Streams(source, svc.store, svc.on_tick)
        await svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "100000"])
        streams.reconcile()
        assert set(streams.tasks) == {BTC}

        await source.queue.put(ConnectionError("socket closed"))
        await source.queue.put(100100.0)
        for _ in range(200):  # wait for the error backoff (1 s) and the tick
            if outbox.sent:
                break
            await asyncio.sleep(0.02)
        assert len(outbox.sent) == 1 and streams.fresh(*BTC)

        streams.flush()
        row = svc.store.db.execute("SELECT * FROM streams").fetchone()
        assert (row["ticks"], row["errors"], row["reconnects"]) == (1, 1, 1)
        assert "socket closed" in row["error"]

        # the alarm fired and is done: nobody watches BTC any more, the task stops
        streams.reconcile()
        assert streams.tasks == {}
        await streams.stop()

    asyncio.run(scenario())


def test_flush_after_reset_keeps_counting(tmp_path: Path) -> None:
    """Regression guard: counters are looked up per event, so a flush mid-stream loses nothing."""

    async def scenario() -> None:
        svc, _, _ = make_service(tmp_path, {BTC: 95000.0})
        source = QueueSource()
        streams = Streams(source, svc.store, svc.on_tick)
        await svc.cmd_alarm(ADMIN, ["BTC/USDT", "ueber", "200000"])
        streams.reconcile()
        await source.queue.put(96000.0)
        await asyncio.sleep(0.05)
        streams.flush()
        await source.queue.put(97000.0)
        await asyncio.sleep(0.05)
        streams.flush()
        ticks = [r[0] for r in svc.store.db.execute("SELECT ticks FROM streams ORDER BY ts")]
        assert ticks == [1, 1]
        await streams.stop()

    asyncio.run(scenario())
