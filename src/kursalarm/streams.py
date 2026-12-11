"""Live prices over WebSocket: one task per (exchange, symbol) that has a price/MA/move alarm.

`reconcile()` starts tasks for new pairs and stops tasks for pairs nobody watches any more.
Each task waits for the next ticker and hands the price to `on_tick`. Errors back off
(1 s, 2 s, 4 s ... up to 60 s) and count as a reconnect; the REST minute round keeps the alarms
working meanwhile. Counters are flushed to the `streams` telemetry table once a minute.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from kursalarm.prices import PriceSource
from kursalarm.store import Store

log = logging.getLogger("kursalarm.streams")

OnTick = Callable[[str, str, float], Awaitable[None]]
MAX_BACKOFF = 60.0
FRESH_S = 90.0  # a live price older than this counts as stale; the minute round uses REST then


@dataclass
class Counters:
    ticks: int = 0
    errors: int = 0
    reconnects: int = 0
    last_error: str | None = None


@dataclass
class Streams:
    source: PriceSource
    store: Store
    on_tick: OnTick
    tasks: dict[tuple[str, str], asyncio.Task[None]] = field(default_factory=dict)
    counters: dict[str, Counters] = field(default_factory=dict)
    last_tick: dict[tuple[str, str], float] = field(default_factory=dict)

    def reconcile(self) -> None:
        wanted = self.store.watched_pairs()
        for pair in wanted - self.tasks.keys():
            self.tasks[pair] = asyncio.create_task(self._run(*pair), name=f"stream {pair}")
        for pair in self.tasks.keys() - wanted:
            self.tasks.pop(pair).cancel()
            self.last_tick.pop(pair, None)

    async def _run(self, exchange: str, symbol: str) -> None:
        backoff = 1.0
        while True:
            try:
                price = await self.source.watch(exchange, symbol)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                c = self._counter(exchange)  # looked up each time: flush() swaps the object
                c.errors += 1
                c.reconnects += 1
                c.last_error = f"{symbol}: {type(e).__name__}: {str(e)[:150]}"
                log.warning("stream %s %s: %s (retry in %.0fs)", exchange, symbol, e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
                continue
            backoff = 1.0
            self._counter(exchange).ticks += 1
            self.last_tick[(exchange, symbol)] = time.time()
            try:
                await self.on_tick(exchange, symbol, price)
            except Exception as e:  # a bug in alarm handling must not kill the stream
                c = self._counter(exchange)
                c.errors += 1
                c.last_error = f"on_tick {symbol}: {type(e).__name__}: {str(e)[:150]}"
                log.exception("on_tick failed")

    def _counter(self, exchange: str) -> Counters:
        return self.counters.setdefault(exchange, Counters())

    def fresh(self, exchange: str, symbol: str, max_age: float = FRESH_S) -> bool:
        t = self.last_tick.get((exchange, symbol))
        return t is not None and time.time() - t <= max_age

    def flush(self) -> None:
        """Write one telemetry row per exchange and reset the counters."""
        symbols: dict[str, int] = {}
        for ex, _ in self.tasks:
            symbols[ex] = symbols.get(ex, 0) + 1
        for ex in set(symbols) | set(self.counters):
            c = self.counters.get(ex, Counters())
            self.store.record_stream(
                ex, symbols.get(ex, 0), c.ticks, c.errors, c.reconnects, c.last_error
            )
            self.counters[ex] = Counters()

    async def stop(self) -> None:
        for task in self.tasks.values():
            task.cancel()
        for task in self.tasks.values():
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.tasks.clear()
