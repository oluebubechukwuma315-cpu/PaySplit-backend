import calendar
from datetime import date


def payday_in(year: int, month: int, payday: int) -> date:
    """31 becomes 30, 29 or 28 when the month is shorter."""
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(payday, last_day))


def expected_salary(
    today: date,
    payday: int,
    set_on: date,
    received_this_month: bool,
) -> tuple[date, str]:
    """Returns (expected date, "expected" or "awaited")."""
    this_month = payday_in(today.year, today.month, payday)
    set_too_late = set_on > this_month

    if received_this_month or set_too_late:
        year, month = today.year, today.month + 1
        if month == 13:
            year, month = year + 1, 1
        return payday_in(year, month, payday), "expected"

    if today > this_month:
        return this_month, "awaited"

    return this_month, "expected"
