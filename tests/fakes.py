"""A fake exchange and a message recorder, so the service runs without network or Telegram."""

from collections.abc import Callable
from pathlib import Path

from kursalarm.prices import Fetch
from kursalarm.service import Service
from kursalarm.store import Store


class FakeSource:
    def __init__(self, prices: dict[tuple[str, str], float]) -> None:
        self.prices = prices
        self.down: set[str] = set()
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

    async def close(self) -> None:
        return None


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, int | None]] = []
        self.fail = False  # simulate Telegram being unreachable

    async def __call__(self, text: str, alarm_id: int | None) -> None:
        if self.fail:
            raise ConnectionError("Telegram unreachable")
        self.sent.append((text, alarm_id))


def make_service(
    tmp_path: Path, prices: dict[tuple[str, str], float]
) -> tuple[Service, FakeSource, Outbox]:
    source = FakeSource(prices)
    outbox = Outbox()
    store = Store(str(tmp_path / "test.db"))
    svc = Service(store, source, ("bybit", "kraken"), "bybit", outbox)
    return svc, source, outbox
