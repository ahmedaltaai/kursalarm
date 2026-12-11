import pytest

from kursalarm.indicators import ema, rsi, sma

# Wilder's own example data (New Concepts in Technical Trading Systems, 1978), as used in the
# widely cited StockCharts RSI walkthrough: 14-period RSI on these closes is about 70.46 at the
# 15th close (first value) and 66.25 at the 16th.
CLOSES = [
    44.34,
    44.09,
    44.15,
    43.61,
    44.33,
    44.83,
    45.10,
    45.42,
    45.84,
    46.08,
    45.89,
    46.03,
    45.61,
    46.28,
    46.28,
    46.00,
]


def test_rsi_matches_reference_first_value() -> None:
    assert rsi(CLOSES[:15], 14) == pytest.approx(70.46, abs=0.05)


def test_rsi_matches_reference_after_smoothing() -> None:
    assert rsi(CLOSES, 14) == pytest.approx(66.25, abs=0.05)


def test_rsi_needs_enough_data() -> None:
    assert rsi(CLOSES[:14], 14) is None


def test_rsi_extremes() -> None:
    assert rsi([float(i) for i in range(1, 30)], 14) == 100.0
    assert rsi([5.0] * 30, 14) == 50.0


def test_sma() -> None:
    assert sma([1, 2, 3, 4, 5], 3) == 4
    assert sma([1, 2], 3) is None


def test_ema_seeded_with_sma() -> None:
    # period 3, k = 0.5: seed (1+2+3)/3 = 2, then 4*0.5 + 2*0.5 = 3, then 5*0.5 + 3*0.5 = 4
    assert ema([1, 2, 3, 4, 5], 3) == pytest.approx(4.0)
