"""Query parameters that more than one route takes."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Query

from app.schemas.common import Day
from app.schemas.transaction import (
    SearchText,
    TransactionStatus,
    TransactionType,
)
from app.services.transactions import TransactionFilters

PageNumber = Annotated[int, Query(ge=1, le=100_000)]
Search = Annotated[SearchText, Query(max_length=100)]
Statuses = Annotated[list[TransactionStatus] | None, Query(alias="status")]
FirstDay = Annotated[Day | None, Query(alias="from")]
LastDay = Annotated[Day | None, Query(alias="to")]


def read_transaction_filters(
    destination: Literal["wallet", "beneficiary"] | None = None,
    types: Annotated[
        list[TransactionType] | None, Query(alias="type")
    ] = None,
    statuses: Statuses = None,
    wallet_id: UUID | None = None,
    beneficiary_id: UUID | None = None,
    first: FirstDay = None,
    last: LastDay = None,
    q: Search = "",
) -> TransactionFilters:
    return TransactionFilters(
        destination=destination,
        types=types or [],
        statuses=statuses or [],
        wallet_id=wallet_id,
        beneficiary_id=beneficiary_id,
        first_day=first,
        last_day=last,
        search=q,
    )


def read_salary_filters(
    statuses: Statuses = None,
    first: FirstDay = None,
    last: LastDay = None,
) -> TransactionFilters:
    return TransactionFilters(
        statuses=statuses or [], first_day=first, last_day=last
    )


TransactionQuery = Annotated[
    TransactionFilters, Depends(read_transaction_filters)
]
SalaryQuery = Annotated[TransactionFilters, Depends(read_salary_filters)]
