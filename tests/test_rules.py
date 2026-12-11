from kursalarm.rules import Alarm, crossed, evaluate


def test_above_fires_when_crossing_up() -> None:
    assert crossed("above", 100, prev=99, cur=101)


def test_above_fires_when_touching_the_mark() -> None:
    assert crossed("above", 100, prev=99, cur=100)


def test_above_does_not_fire_while_staying_above() -> None:
    # Fire once: if the price was already above, the next check must not fire again.
    assert not crossed("above", 100, prev=101, cur=105)


def test_above_does_not_fire_below() -> None:
    assert not crossed("above", 100, prev=90, cur=99.99)


def test_below_fires_when_crossing_down() -> None:
    assert crossed("below", 95, prev=96, cur=94)


def test_below_does_not_fire_while_staying_below() -> None:
    assert not crossed("below", 95, prev=94, cur=90)


def test_no_previous_price_uses_current_side() -> None:
    assert crossed("above", 100, prev=None, cur=100)
    assert not crossed("above", 100, prev=None, cur=99)
    assert crossed("below", 100, prev=None, cur=100)


def _alarm(id: int, direction: str = "above", threshold: float = 100, last: float = 90) -> Alarm:
    return Alarm(id, "bybit", "BTC/USDT", direction, threshold, last)  # type: ignore[arg-type]


def test_evaluate_splits_fired_updated_missing() -> None:
    alarms = [
        _alarm(1, "above", 100, 90),  # crosses → fired
        _alarm(2, "above", 200, 90),  # stays below → updated
        Alarm(3, "kraken", "ETH/USD", "below", 10, 20),  # no price → missing
    ]
    out = evaluate(alarms, {("bybit", "BTC/USDT"): 150.0})
    assert [(a.id, p) for a, p in out.fired] == [(1, 150.0)]
    assert out.updated == [(2, 150.0)]
    assert [a.id for a in out.missing] == [3]


def test_evaluate_gap_jump_still_fires() -> None:
    # The bot was down for an hour and the price jumped far past the mark: still one alarm.
    out = evaluate([_alarm(1, "above", 100, 90)], {("bybit", "BTC/USDT"): 500.0})
    assert len(out.fired) == 1
