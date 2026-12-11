"""Alarm logic: kinds, values, and the armed/cooling state machine. Pure functions, no I/O.

Every alarm kind reduces to one number compared with a threshold:
    price  value = live price             threshold = the mark
    ma     value = live price             threshold = moving average (changes over time)
    rsi    value = RSI                    threshold = the level (0-100)
    move   value = % change over window   threshold = +P (plus) or -P (minus)

States (column `armed`):
    armed   --(value beyond threshold)-->            fire
            one-shot: status 'fired' (final); repeat: cooling
    cooling --(value back by margin, cooldown over)--> armed
An alarm is only created while its condition is NOT met, so "armed and beyond" always means
the value crossed the threshold since we last looked.
"""

from dataclasses import dataclass
from typing import Literal

Direction = Literal["above", "below"]
Kind = Literal["price", "ma", "ema", "rsi", "move"]

PRICE_MARGIN = 0.005  # re-arm a repeat price/MA alarm after a 0.5 % move back
RSI_MARGIN = 3.0  # ... an RSI alarm after 3 points back


@dataclass(frozen=True)
class Alarm:
    id: int
    exchange: str
    symbol: str
    direction: Direction
    threshold: float
    last_value: float | None = None
    kind: Kind = "price"
    chat_id: int = 0
    period: int | None = None  # MA/EMA/RSI length
    timeframe: str | None = None  # candle size for MA/EMA/RSI
    window_min: int | None = None  # move: look-back window in minutes
    repeat: bool = False
    armed: bool = True
    note: str | None = None
    pending_value: float | None = None  # fired, message not delivered yet
    pending_at: float | None = None
    fire_count: int = 0
    last_fired_at: float | None = None


def beyond(direction: Direction, value: float, threshold: float) -> bool:
    """True if the condition is met. Touching the mark counts."""
    return value >= threshold if direction == "above" else value <= threshold


def margin(kind: Kind, threshold: float) -> float:
    if kind == "rsi":
        return RSI_MARGIN
    if kind == "move":
        return abs(threshold) / 2
    return abs(threshold) * PRICE_MARGIN


def back_by_margin(kind: Kind, direction: Direction, value: float, threshold: float) -> bool:
    """True once a fired repeat alarm's value has moved back far enough to arm again."""
    m = margin(kind, threshold)
    return value <= threshold - m if direction == "above" else value >= threshold + m


Action = Literal["fire", "rearm", "none"]


def step(alarm: Alarm, value: float, threshold: float, now: float, cooldown_s: float) -> Action:
    """What to do with this alarm given its current value and (possibly moving) threshold."""
    if alarm.armed:
        return "fire" if beyond(alarm.direction, value, threshold) else "none"
    if not alarm.repeat:
        return "none"
    cooled = alarm.last_fired_at is None or now - alarm.last_fired_at >= cooldown_s
    if cooled and back_by_margin(alarm.kind, alarm.direction, value, threshold):
        return "rearm"
    return "none"


def move_percent(price: float, reference: float) -> float:
    return (price / reference - 1) * 100
