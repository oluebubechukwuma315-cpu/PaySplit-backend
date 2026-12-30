from datetime import date, datetime, time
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
