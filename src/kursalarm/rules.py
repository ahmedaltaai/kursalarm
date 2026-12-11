"""Crossing logic: when does an alarm fire? Pure functions, no I/O.

An alarm watches one symbol on one exchange for a move "above" or "below" a threshold.
It fires once, on the first check where the price has crossed the threshold since the
previous price we saw. After that it is marked fired and never fires again.
"""

from dataclasses import dataclass
from typing import Literal

Direction = Literal["above", "below"]


@dataclass(frozen=True)
class Alarm:
    id: int
    exchange: str
    symbol: str
    direction: Direction
    threshold: float
    last_price: float | None  # price at the previous check (or when the alarm was set)
    pending_price: float | None = None  # crossed, but the message could not be sent yet


def already_beyond(direction: Direction, threshold: float, price: float) -> bool:
    """True if an alarm set now would make no sense: the price is already past the mark."""
    if direction == "above":
        return price >= threshold
    return price <= threshold


def crossed(direction: Direction, threshold: float, prev: float | None, cur: float) -> bool:
    """True if the price moved across the threshold between `prev` and `cur`.

    Touching the mark counts (>= / <=). Without a previous price, being past the mark counts.
    """
    if prev is None:
        return already_beyond(direction, threshold, cur)
    if direction == "above":
        return prev < threshold <= cur
    return prev > threshold >= cur


@dataclass(frozen=True)
class Outcome:
    fired: list[tuple[Alarm, float]]  # (alarm, price that triggered it)
    updated: list[tuple[int, float]]  # (alarm id, new last_price) for alarms that stay active
    missing: list[Alarm]  # alarms whose price could not be fetched this round


def evaluate(alarms: list[Alarm], prices: dict[tuple[str, str], float]) -> Outcome:
    """Decide for every active alarm: fire, update its last price, or skip (no price)."""
    fired: list[tuple[Alarm, float]] = []
    updated: list[tuple[int, float]] = []
    missing: list[Alarm] = []
    for alarm in alarms:
        price = prices.get((alarm.exchange, alarm.symbol))
        if alarm.pending_price is not None:
            # Already crossed earlier; the message still has to go out, whatever the price now.
            fired.append((alarm, alarm.pending_price))
        elif price is None:
            missing.append(alarm)
        elif crossed(alarm.direction, alarm.threshold, alarm.last_price, price):
            fired.append((alarm, price))
        else:
            updated.append((alarm.id, price))
    return Outcome(fired=fired, updated=updated, missing=missing)
