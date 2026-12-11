from dataclasses import replace

from kursalarm.rules import Alarm, back_by_margin, beyond, move_percent, step

A = Alarm(1, "bybit", "BTC/USDT", "above", 100.0)


def test_beyond_touching_counts() -> None:
    assert beyond("above", 100, 100) and beyond("below", 100, 100)
    assert not beyond("above", 99.99, 100) and not beyond("below", 100.01, 100)


def test_armed_alarm_fires_when_beyond() -> None:
    assert step(A, 101, 100, now=0, cooldown_s=900) == "fire"
    assert step(A, 99, 100, now=0, cooldown_s=900) == "none"


def test_one_shot_alarm_never_rearms() -> None:
    fired = replace(A, armed=False)
    assert step(fired, 50, 100, now=10_000, cooldown_s=900) == "none"


def test_repeat_rearms_only_after_margin_and_cooldown() -> None:
    cooling = replace(A, armed=False, repeat=True, last_fired_at=0)
    assert step(cooling, 99.8, 100, now=1000, cooldown_s=900) == "none"  # back < 0.5 %
    assert step(cooling, 99.4, 100, now=100, cooldown_s=900) == "none"  # cooldown not over
    assert step(cooling, 99.4, 100, now=1000, cooldown_s=900) == "rearm"


def test_cooling_alarm_does_not_fire_while_beyond() -> None:
    cooling = replace(A, armed=False, repeat=True, last_fired_at=0)
    assert step(cooling, 150, 100, now=10_000, cooldown_s=900) == "none"


def test_margins_per_kind() -> None:
    assert back_by_margin("rsi", "below", 33.1, 30)  # RSI: 3 points
    assert not back_by_margin("rsi", "below", 32.9, 30)
    assert back_by_margin("move", "below", -2.4, -5)  # move: half of 5 %
    assert not back_by_margin("move", "below", -2.6, -5)


def test_move_percent() -> None:
    assert abs(move_percent(95, 100) + 5.0) < 1e-9
