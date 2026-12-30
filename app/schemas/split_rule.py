from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import CleanText, PatchRequest

DestinationType = Literal["wallet", "beneficiary"]
Method = Literal["fixed", "percentage"]
RuleStatus = Literal["draft", "active", "paused"]

RuleName = Annotated[CleanText, Field(min_length=1, max_length=80)]
Priority = Annotated[int, Field(ge=1, le=10)]
# Kobo, up to ₦10 billion.
Amount = Annotated[int, Field(gt=0, le=10**12)]
Percentage = Annotated[Decimal, Field(gt=0, le=100, decimal_places=2)]


def check_how_much(
    method: str | None,
    amount: int | None,
    percentage: Decimal | None,
) -> None:
    if method == "fixed" and (amount is None or percentage is not None):
        raise ValueError("A fixed rule needs an amount and no percentage.")

    if method == "percentage" and (percentage is None or amount is not None):
        raise ValueError("A percentage rule needs a percentage and no amount.")

    if method is None and (amount is not None or percentage is not None):
        raise ValueError("Send the method with its amount or percentage.")


class SplitRuleCreateRequest(BaseModel):
    name: RuleName
    destination_type: DestinationType
    destination_id: UUID
    method: Method
    amount: Amount | None = None
    percentage: Percentage | None = None
    priority: Priority = 10

    @model_validator(mode="after")
    def check(self):
        check_how_much(self.method, self.amount, self.percentage)
        return self


class SplitRuleUpdateRequest(PatchRequest):
    """The destination can't change. Delete the rule and make a new one."""

    required_fields = frozenset({"name", "method", "priority"})

    name: RuleName | None = None
    method: Method | None = None
    amount: Amount | None = None
    percentage: Percentage | None = None
    priority: Priority | None = None

    @model_validator(mode="after")
    def check(self):
        check_how_much(self.method, self.amount, self.percentage)
        return self


class DestinationOut(BaseModel):
    type: str
    id: UUID
    name: str
    # The bank for a beneficiary, the category for a wallet.
    detail: str


class SplitRuleBriefOut(BaseModel):
    """What a wallet or beneficiary page needs to know about its rule."""

    id: UUID
    name: str
    status: str
    method: str
    amount: int | None
    # Text, such as "12.5", so no app turns it into a float.
    percentage: str | None
    priority: int


class SplitRuleOut(SplitRuleBriefOut):
    destination: DestinationOut
    allocated_this_month: int
    created_at: datetime
    updated_at: datetime


class SummarySegmentOut(BaseModel):
    rule_id: UUID
    name: str
    amount: int


class SplitRuleSummaryOut(BaseModel):
    """Estimates, based on the monthly salary the user told us."""

    monthly_salary: int | None
    total_allocated: int | None
    allocated_percent: int | None
    remaining: int | None
    segments: list[SummarySegmentOut]
    # exceeds_salary
    warnings: list[str]
