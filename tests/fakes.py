"""A fake exchange and a message recorder, so the service runs without network or Telegram."""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

from kursalarm.prices import Candle, Fetch
from kursalarm.service import Service
from kursalarm.store import Store

ADMIN = 1000
FRIEND = 2000


class FakeSource:
    def __init__(self, prices: dict[tuple[str, str], float]) -> None:
        self.prices = prices
        self.down: set[str] = set()
        # closes per (exchange, symbol, timeframe), oldest first; the last one is "forming"
        self.closes: dict[tuple[str, str, str], list[float]] = {}
        # Runs during fetch, to simulate something happening while the round waits on the network.
        self.on_fetch: Callable[[], None] | None = None

    async def symbol_exists(self, exchange: str, symbol: str) -> bool:
        return (exchange, symbol) in self.prices

    async def similar_symbols(self, exchange: str, symbol: str) -> list[str]:
        base = symbol.split("/")[0]
        return sorted(s for (e, s) in self.prices if e == exchange and s.startswith(base + "/"))

    async def fetch(self, exchange: str, symbols: list[str]) -> Fetch:
        if self.on_fetch is not None:
            hook, self.on_fetch = self.on_fetch, None
            hook()
        if exchange in self.down:
            return Fetch(exchange, {}, {s: "NetworkError: down" for s in symbols}, 5)
        got = {s: self.prices[(exchange, s)] for s in symbols if (exchange, s) in self.prices}
        errs = {s: "BadSymbol" for s in symbols if s not in got}
        return Fetch(exchange, got, errs, 5)

    async def candles(self, exchange: str, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        closes = self.closes.get((exchange, symbol, timeframe))
        if closes is None:
            # Flat history at the current price: one candle per timeframe step, ending now.
            closes = [self.prices[(exchange, symbol)]] * limit
        step_ms = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}.get(
            timeframe, 86400
        ) * 1000
        now_ms = int(time.time() * 1000)
        n = len(closes)
        return [
            [float(now_ms - (n - 1 - i) * step_ms), c, c, c, c, 1.0]
            for i, c in enumerate(closes[-limit:] if limit < n else closes)
        ]

    async def watch(self, exchange: str, symbol: str) -> float:
        raise NotImplementedError("tests call Service.on_tick directly")

    async def close(self) -> None:
        return None


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, tuple[int, int] | None]] = []
        self.fail = False  # simulate Telegram being unreachable

    async def __call__(self, chat_id: int, text: str, buttons: tuple[int, int] | None) -> None:
        await asyncio.sleep(0)  # like a real network call: lets other tasks run meanwhile
        if self.fail:
            raise ConnectionError("Telegram unreachable")
        self.sent.append((chat_id, text, buttons))

    def texts(self, chat_id: int | None = None) -> list[str]:
        return [t for c, t, _ in self.sent if chat_id is None or c == chat_id]


def make_service(
    tmp_path: Path, prices: dict[tuple[str, str], float]
) -> tuple[Service, FakeSource, Outbox]:
    source = FakeSource(prices)
    outbox = Outbox()
    store = Store(str(tmp_path / "test.db"))
    store.ensure_admin(ADMIN)
    svc = Service(store, source, ("bybit", "kraken"), "bybit", outbox, bot_username="kursbot")
    return svc, source, outbox


async def add_friend(svc: Service) -> None:
    """Invite FRIEND through the admin, the way it happens in the chat."""
    text = svc.cmd_invite(ADMIN)
    code = text.split("start=")[1].split()[0]
    await svc.join(FRIEND, "Max", code)
