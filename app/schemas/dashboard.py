"""The dashboard. All amounts are in kobo."""

from datetime import date
from typing import Annotated

from pydantic import BaseModel, Field

from app.schemas.transaction import TransactionItemOut
from app.schemas.wallet import WalletOut

# For example 2026-06.
Month = Annotated[str, Field(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]


class PeriodOut(BaseModel):
    from_: date = Field(serialization_alias="from")
    to: date


class SetupStepOut(BaseModel):
    # signup, kyc, setup_checklist
    key: str
    done: bool


class SetupOut(BaseModel):
    percent: int
    steps: list[SetupStepOut]


class SalaryAccountOut(BaseModel):
    # not_created, pending, active, failed
    status: str
    account_number_masked: str | None
    account_name: str | None
    # Now, whatever the period is.
    balance: int


class AllocatedOut(BaseModel):
    """Money that arrived. Not what's still on its way."""

    total: int
    to_wallets: int
    to_beneficiaries: int
    # Null when no salary came in.
    percent_of_salary: int | None
    active_rules: int


class RemainingOut(BaseModel):
    amount: int
    percent: int | None


class WalletsOut(BaseModel):
    total: int
    count: int
    with_target: int
    # The first three.
    items: list[WalletOut]


class NextSplitOut(BaseModel):
    date: date | None
    # not_set, expected, awaited
    salary_status: str
    # available when a salary is waiting for Run Now, else unavailable
    funds: str


class DashboardOut(BaseModel):
    period: PeriodOut
    setup: SetupOut
    salary_account: SalaryAccountOut
    salary_received: int
    allocated: AllocatedOut
    remaining: RemainingOut
    wallets: WalletsOut
    next_split: NextSplitOut
    recent_transactions: list[TransactionItemOut]


class CashFlowMonthOut(BaseModel):
    # For example 2026-06.
    month: str
    to_wallets: int
    to_beneficiaries: int
