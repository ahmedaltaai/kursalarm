"""Indicator maths on candle closes. Pure functions; oldest value first."""


def sma(closes: list[float], period: int) -> float | None:
    """Simple moving average of the last `period` closes."""
    if period <= 0 or len(closes) < period:
        return None
    return sum(closes[-period:]) / period


def ema(closes: list[float], period: int) -> float | None:
    """Exponential moving average, seeded with the SMA of the first `period` closes."""
    if period <= 0 or len(closes) < period:
        return None
    k = 2 / (period + 1)
    value = sum(closes[:period]) / period
    for c in closes[period:]:
        value = c * k + value * (1 - k)
    return value


def rsi(closes: list[float], period: int = 14) -> float | None:
    """Relative Strength Index with Wilder's smoothing (as TradingView and most charts use).

    Needs at least period + 1 closes; more history makes it converge to the chart value.
    """
    if period <= 0 or len(closes) < period + 1:
        return None
    gains = losses = 0.0
    for prev, cur in zip(closes[:period], closes[1 : period + 1], strict=True):
        change = cur - prev
        gains += max(change, 0.0)
        losses += max(-change, 0.0)
    avg_gain, avg_loss = gains / period, losses / period
    for prev, cur in zip(closes[period:], closes[period + 1 :], strict=False):
        change = cur - prev
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)
