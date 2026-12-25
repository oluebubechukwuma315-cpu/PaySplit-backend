from datetime import date

from app.core.errors import AppError


def check_period(
    first: date | None,
    last: date | None,
    max_days: int | None = None,
) -> None:
    if first is None or last is None:
        return

    if last < first:
        raise AppError(422, "invalid_period", "to can't be before from.")

    if max_days is not None and (last - first).days >= max_days:
        raise AppError(
            422, "invalid_period", "Ask for 12 months at most."
        )
