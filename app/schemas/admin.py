from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.split import SplitDetailOut
from app.schemas.transaction import TransactionItemOut

# Every user is in exactly one of these groups.
Verification = Literal["verified", "pending_review", "unverified"]


class PersonOut(BaseModel):
    id: UUID
    name: str
    email: str


# ---------------------------------------------------------
# USERS
# ---------------------------------------------------------

class MaskedAccountOut(BaseModel):
    # pending, active, failed
    status: str
    bank_name: str | None
    account_number_masked: str | None


class PayInAllowedOut(BaseModel):
    allowed: bool
    # kyc_not_approved, no_salary_account, account_inactive, or null
    reason: str | None


class AdminUserOut(PersonOut):
    """One row in the user list."""

    country: str | None
    joined_at: datetime
    kyc_status: str
    kyc_id_type: str | None
    salary_account: MaskedAccountOut | None
    total_received: int
    monthly_salary: int | None
    payday: int | None
    paid_this_month: bool
    pay_in: PayInAllowedOut


class AdminKycOut(BaseModel):
    status: str
    id_type: str | None
    id_number_masked: str | None
    # On the government's record. The admin compares it when reviewing.
    legal_name: str | None
    name_matches: bool | None
    failure_reason: str | None
    # automatic, admin, or null before there's a decision
    reviewed_by: str | None
    reviewed_at: datetime | None


class WalletCardOut(BaseModel):
    count: int
    total_balance: int


class BeneficiaryCardOut(BaseModel):
    count: int
    categories: int


class AdminUserDetailOut(AdminUserOut):
    phone_number: str | None
    employer: str | None
    next_expected_date: date | None
    wallets: WalletCardOut
    beneficiaries: BeneficiaryCardOut
    active_rules: int
    kyc: AdminKycOut


class AdminTransactionOut(TransactionItemOut):
    # True: an admin started this salary to test the app.
    is_test: bool


# ---------------------------------------------------------
# SALARY PAYMENTS
# ---------------------------------------------------------

class SalaryPaymentOut(AdminTransactionOut):
    user: PersonOut
    # The payment at Paystack.
    provider_reference: str | None
    # pending, successful, partially_completed, failed, or null: no split
    split_status: str | None


class SalaryPaymentDetailOut(SalaryPaymentOut):
    split: SplitDetailOut | None
    remaining: int
    pay_in_id: UUID | None


# ---------------------------------------------------------
# TEST PAY-INS
# ---------------------------------------------------------

class PayInRequest(BaseModel):
    user_id: UUID
    # Kobo, up to ₦10 billion.
    amount: int = Field(gt=0, le=10**12)


class PayInOut(BaseModel):
    id: UUID
    # submitted, confirmed, expired
    status: str
    user: PersonOut
    admin: PersonOut
    amount_submitted: int
    # These stay null until the money has really arrived.
    amount_confirmed: int | None
    provider_reference: str | None
    salary_payment_id: UUID | None
    split_status: str | None
    created_at: datetime
    confirmed_at: datetime | None


class PayToOut(BaseModel):
    """The one place an admin sees a full number: they must pay into it."""

    account_number: str
    account_name: str | None
    bank_name: str | None
    instructions: str


class PayInDetailOut(PayInOut):
    # Only while it's submitted.
    pay_to: PayToOut | None
    split: SplitDetailOut | None
    remaining: int | None


# ---------------------------------------------------------
# OVERVIEW
# ---------------------------------------------------------

class UserCountsOut(BaseModel):
    """total = verified + pending_review + unverified"""

    total: int
    verified: int
    verified_percent: int
    pending_review: int
    unverified: int


class SalaryPaidOut(BaseModel):
    total: int
    # How much of the total came from admins testing the app.
    from_test_pay_ins: int
    users_paid: int


class AdminOverviewOut(BaseModel):
    users: UserCountsOut
    salary_paid: SalaryPaidOut
    recent_users: list[AdminUserOut]
    recent_salary_payments: list[SalaryPaymentOut]
