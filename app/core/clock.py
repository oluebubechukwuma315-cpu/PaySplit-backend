from datetime import date, datetime
from zoneinfo import ZoneInfo

# Dates are stored in UTC. "Today" and "this month" mean Lagos.
LAGOS = ZoneInfo("Africa/Lagos")


def lagos_now() -> datetime:
    return datetime.now(LAGOS)


def lagos_today() -> date:
    return lagos_now().date()
