from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Dates are stored in UTC. "Today" and "this month" mean Lagos.
LAGOS = ZoneInfo("Africa/Lagos")


def lagos_now() -> datetime:
    return datetime.now(LAGOS)


def lagos_today() -> date:
    return lagos_now().date()


def lagos_midnight(day: date) -> datetime:
    """The moment this day starts in Lagos."""
    return datetime.combine(day, time.min, tzinfo=LAGOS)


def lagos_days(first: date, last: date) -> tuple[datetime, datetime]:
    """From the start of the first day to the end of the last one.

    The end is the next midnight, so use < with it, never <=.
    """
    return lagos_midnight(first), lagos_midnight(last + timedelta(days=1))
