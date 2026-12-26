"""How we write money and dates for people."""

from datetime import date, datetime

from app.core.clock import LAGOS


def format_naira(kobo: int) -> str:
    """85000050 becomes ₦850,000.50. Whole numbers only, no floats."""
    naira, rest = divmod(kobo, 100)
    return f"₦{naira:,}.{rest:02d}"


def format_day(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def format_moment(when: datetime) -> str:
    when = when.astimezone(LAGOS)
    return f"{format_day(when)}, {when:%H:%M} (Lagos time)"
