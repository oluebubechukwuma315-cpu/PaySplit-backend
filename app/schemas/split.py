from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class SplitRunRequest(BaseModel):
    payin_id: UUID


class PlannedRuleOut(BaseModel):
    rule_id: UUID
    rule_name: str
    # wallet, beneficiary
    destination_type: str
    destination_name: str
    method: str
    amount: int | None
    # Text, such as "12.5".
    percentage: str | None
    priority: int
    requested_amount: int
    # What was left when this rule's turn came.
    available_amount: int
    # Why it's skipped, or null.
    reason: str | None


class SplitPreviewOut(BaseModel):
    payin_id: UUID
    salary_amount: int
    received_at: datetime | None
    rules: list[PlannedRuleOut]
    remaining: int
    # Other salaries that also have no split yet.
    more_waiting: int


class SplitAllocationOut(PlannedRuleOut):
    id: UUID
    # success, pending, failed, skipped
    status: str
    actual_amount: int
    transaction_id: UUID | None


class SplitOut(BaseModel):
    id: UUID
    payin_id: UUID
    # auto, manual
    trigger: str
    # pending, successful, partially_completed, failed
    status: str
    salary_amount: int
    # These count money that has arrived or is on its way.
    to_wallets: int
    to_beneficiaries: int
    remaining: int
    created_at: datetime
    completed_at: datetime | None


class SplitDetailOut(SplitOut):
    allocations: list[SplitAllocationOut]
