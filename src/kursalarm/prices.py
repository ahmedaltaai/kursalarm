"""Public prices from the exchanges through ccxt. No API keys: only public endpoints are used.

One ccxt.pro client per exchange does both:
- REST (fetch_ticker, fetch_ohlcv, load_markets) for the minute round and indicators;
- WebSocket (watch_ticker) for live prices. ccxt.pro is part of the free MIT ccxt package.
"""

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Protocol

import ccxt.pro as ccxt_pro

from kursalarm.parse import rank_similar

Candle = list[float]  # [timestamp ms, open, high, low, close, volume]


@dataclass(frozen=True)
class Fetch:
    """Result of one round of price requests to one exchange."""

    exchange: str
    prices: dict[str, float]  # symbol → last price
    errors: dict[str, str]  # symbol → error text
    duration_ms: int


class PriceSource(Protocol):
    """What the bot needs from an exchange. The tests use a fake one."""

    async def symbol_exists(self, exchange: str, symbol: str) -> bool: ...
    async def similar_symbols(self, exchange: str, symbol: str) -> list[str]: ...
    async def fetch(self, exchange: str, symbols: list[str]) -> Fetch: ...
    async def candles(
        self, exchange: str, symbol: str, timeframe: str, limit: int
    ) -> list[Candle]: ...
    async def watch(self, exchange: str, symbol: str) -> float: ...
    async def close(self) -> None: ...


class CcxtSource:
    """Keeps one ccxt client per exchange, loads its markets once and again each day."""

    MARKETS_MAX_AGE = 24 * 3600

    def __init__(self, exchanges: tuple[str, ...]) -> None:
        self.clients: dict[str, Any] = {
            name: getattr(ccxt_pro, name)({"enableRateLimit": True, "timeout": 15000})
            for name in exchanges
        }
        self.loaded_at: dict[str, float] = {}

    async def _markets(self, exchange: str) -> dict[str, Any]:
        client = self.clients[exchange]
        age = time.time() - self.loaded_at.get(exchange, 0)
        if age > self.MARKETS_MAX_AGE:
            try:
                await client.load_markets(reload=True)
                self.loaded_at[exchange] = time.time()
            except Exception:
                if not client.markets:
                    raise  # never loaded: nothing to fall back on
                # Keep yesterday's markets and try the reload again in 5 minutes.
                self.loaded_at[exchange] = time.time() - self.MARKETS_MAX_AGE + 300
        markets: dict[str, Any] = client.markets
        return markets

    async def symbol_exists(self, exchange: str, symbol: str) -> bool:
        return symbol in await self._markets(exchange)

    async def similar_symbols(self, exchange: str, symbol: str) -> list[str]:
        """Active spot pairs with the same base coin, e.g. BTC/USD and BTC/EUR for 'BTC/USDX'."""
        base = symbol.split("/")[0]
        markets = await self._markets(exchange)
        found = [
            s
            for s, m in markets.items()
            if m.get("base") == base and m.get("spot") and m.get("active")
        ]
        return rank_similar(found)

    async def fetch(self, exchange: str, symbols: list[str]) -> Fetch:
        client = self.clients[exchange]
        start = time.monotonic()
        prices: dict[str, float] = {}
        errors: dict[str, str] = {}
        try:
            await self._markets(exchange)
        except Exception as e:  # exchange down: every symbol fails this round
            msg = f"{type(e).__name__}: {str(e)[:200]}"
            return Fetch(exchange, {}, {s: msg for s in symbols}, _ms(start))
        results = await asyncio.gather(
            *(client.fetch_ticker(s) for s in symbols), return_exceptions=True
        )
        for symbol, result in zip(symbols, results, strict=True):
            if isinstance(result, BaseException):
                errors[symbol] = f"{type(result).__name__}: {str(result)[:200]}"
                continue
            price = _last(result)
            if price is None:
                errors[symbol] = "Kein Kurs in der Antwort"
            else:
                prices[symbol] = price
        return Fetch(exchange, prices, errors, _ms(start))

    async def candles(self, exchange: str, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        await self._markets(exchange)
        rows: list[Candle] = await self.clients[exchange].fetch_ohlcv(
            symbol, timeframe, limit=limit
        )
        return rows

    async def watch(self, exchange: str, symbol: str) -> float:
        """Wait for the next live price over the exchange's WebSocket."""
        await self._markets(exchange)
        ticker = await self.clients[exchange].watch_ticker(symbol)
        price = _last(ticker)
        if price is None:
            raise ValueError("Kein Kurs im Ticker")
        return price

    async def close(self) -> None:
        for client in self.clients.values():
            await client.close()


def _last(ticker: dict[str, Any]) -> float | None:
    last = ticker.get("last") or ticker.get("close")
    if isinstance(last, int | float) and last > 0:
        return float(last)
    return None


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
