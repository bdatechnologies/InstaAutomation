"""The clock of the time zones a team can pick for its working hours.

A zone is stored as minutes from UTC. Three of them stand for a place that moves its clocks in
summer, so those minutes alone are an hour off for half of the year. The rules are written out
here because not every computer the app runs on has the time zone files Python would read.
"""

from datetime import UTC, datetime, timedelta

UK = 60
US_EASTERN = -300
US_PACIFIC = -480
_HOUR = timedelta(hours=1)


def _sunday(year: int, month: int, nth: int, hour: int) -> datetime:
    """The nth Sunday of a month (0: the last one of a month with 31 days), at this hour UTC."""
    first = datetime(year, month, 1 if nth else 25, hour, tzinfo=UTC)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * max(0, nth - 1))


def _standard(stored: int) -> timedelta:
    return timedelta(0) if stored == UK else timedelta(minutes=stored)


def offset_at(stored: int, at: datetime) -> timedelta:
    """How far this zone's clock is from UTC at a moment."""
    standard = _standard(stored)
    year = at.year
    if stored == UK:
        summer = _sunday(year, 3, 0, 1) <= at < _sunday(year, 10, 0, 1)
    elif stored in (US_EASTERN, US_PACIFIC):
        # At 2 am on their own clock, which in autumn still shows summer time.
        summer = _sunday(year, 3, 2, 2) <= at + standard < _sunday(year, 11, 1, 1)
    else:
        summer = False
    return standard + _HOUR if summer else standard


def local(stored: int, at_ms: int) -> datetime:
    """What a clock in this zone shows at a moment (its UTC label means nothing)."""
    at = datetime.fromtimestamp(at_ms / 1000, UTC)
    return at + offset_at(stored, at)


def moment_ms(stored: int, wall: datetime) -> int:
    """The moment a clock in this zone shows this time: the way back from `local`."""
    return int((wall - offset_at(stored, wall - _standard(stored))).timestamp() * 1000)
