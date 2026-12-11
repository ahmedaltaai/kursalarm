"""When is the next daily heartbeat due? Pure function, so it can be tested with fixed clocks."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo


def seconds_until(hour: int, tz: ZoneInfo, now: datetime) -> float:
    """Seconds from `now` (timezone-aware) until the next `hour`:00 in `tz`.

    Correct across daylight-saving changes, because the target is built in local time.
    """
    local = now.astimezone(tz)
    target = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= local:
        target = (target + timedelta(days=1)).replace(hour=hour)
        # Rebuild from the date so a DST shift between today and tomorrow is applied.
        target = datetime(target.year, target.month, target.day, hour, tzinfo=tz)
    # Subtract in UTC: Python subtracts same-tzinfo datetimes by wall clock, which is
    # an hour off on the night the clocks change.
    return (target.astimezone(UTC) - local.astimezone(UTC)).total_seconds()
