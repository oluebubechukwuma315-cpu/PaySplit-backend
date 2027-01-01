from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict

from app.schemas.common import CleanText

TransactionType = Literal[
    "salary_in",
    "wallet_allocation",
    "beneficiary_transfer",
    "wallet_to_salary",
]
TransactionStatus = Literal[
    "pending",
    "retrying",
    "success",
    "failed",
    "reversed",
]


def refuse_one_letter(value: str) -> str:
    if len(value) == 1:
        raise ValueError("Type at least 2 characters.")
    return value


# Empty means no search.
SearchText = Annotated[CleanText, AfterValidator(refuse_one_letter)]


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    reference: str
    type: str
    status: str
    amount: int
    fee: int
    currency: str
    source_name: str | None
    destination_name: str | None
    created_at: datetime
    completed_at: datetime | None


class TransactionItemOut(TransactionOut):
    """One row in the history."""

    # in, out, internal
    direction: str
    description: str | None
    category: str | None


class TransactionDetailOut(TransactionItemOut):
    # wallet, beneficiary, salary
    destination_type: str
    wallet_id: UUID | None
    beneficiary_id: UUID | None
    # The employer's payment at Paystack. Only salaries have one.
    provider_reference: str | None
    # Our own short code, never the bank's words.
    failure_reason: str | None
    # The split this belongs to, if any.
    split_id: UUID | None
    rule_name: str | None
    receipt_available: bool
