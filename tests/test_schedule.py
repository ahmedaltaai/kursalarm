from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from kursalarm.schedule import seconds_until

VIE = ZoneInfo("Europe/Vienna")


def test_later_today() -> None:
    now = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)  # 07:00 in Vienna (winter, UTC+1)
    assert seconds_until(8, VIE, now) == 3600


def test_already_past_goes_to_tomorrow() -> None:
    now = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)  # 09:00 Vienna
    assert seconds_until(8, VIE, now) == 23 * 3600


def test_exactly_on_time_goes_to_tomorrow() -> None:
    now = datetime(2026, 12, 11, 7, 0, tzinfo=UTC)  # 08:00 Vienna, just sent
    assert seconds_until(8, VIE, now) == 24 * 3600


def test_across_spring_dst_change() -> None:
    # 28 Mar 2026 09:00 Vienna (UTC+1) → 29 Mar 08:00 Vienna (UTC+2): only 22 hours.
    now = datetime(2026, 3, 28, 8, 0, tzinfo=UTC)
    assert seconds_until(8, VIE, now) == 22 * 3600
