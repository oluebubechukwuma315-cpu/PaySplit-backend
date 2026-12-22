from collections.abc import Sequence

from sqlalchemy import Row, Select, func
from sqlalchemy.orm import Session

PAGE_SIZE = 20


def fetch_page(
    db: Session,
    query: Select,
    page: int,
) -> tuple[Sequence[Row], int]:
    """One page of rows, and how many there are in total.

    Order the query by something unique, such as the id last. Otherwise
    a row can repeat on the next page, or go missing.
    """
    rows = db.execute(
        query.limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)
    ).all()

    total = db.scalar(
        query.order_by(None).with_only_columns(
            func.count(),
            maintain_column_froms=True,
        )
    )

    return rows, total
