from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header

from app.api.deps import AdminUser, Client, DbSession
from app.api.filters import PageNumber, SalaryQuery, Search, TransactionQuery
from app.models.user import User
from app.schemas.admin import (
    AdminOverviewOut,
    AdminTransactionOut,
    AdminUserDetailOut,
    AdminUserOut,
    PayInDetailOut,
    PayInOut,
    PayInRequest,
    SalaryPaymentDetailOut,
    SalaryPaymentOut,
    Verification,
)
from app.schemas.beneficiary import BeneficiaryOut
from app.schemas.common import Page
from app.schemas.kyc import KycReviewRequest, KycStatusOut
from app.schemas.split import SplitDetailOut, SplitOut
from app.schemas.split_rule import RuleStatus, SplitRuleOut
from app.schemas.wallet import WalletOut
from app.services import admin_pay_ins, admin_salaries, admin_users
from app.services import beneficiary as beneficiary_service
from app.services import split_rule as split_rule_service
from app.services import splits as split_service
from app.services import wallet as wallet_service
from app.services.kyc import review_kyc

router = APIRouter(prefix="/admin", tags=["Admin"])


def find_customer(user_id: UUID, admin: AdminUser, db: DbSession) -> User:
    """The user in the address, once we know an admin is asking."""
    return admin_users.find_customer(db, user_id)


Customer = Annotated[User, Depends(find_customer)]


@router.get("/overview", response_model=AdminOverviewOut)
def get_overview(admin: AdminUser, db: DbSession):
    return admin_salaries.get_overview(db)


@router.post("/kyc/{user_id}/review", response_model=KycStatusOut)
def review_kyc_route(
    user_id: UUID,
    body: KycReviewRequest,
    admin: AdminUser,
    db: DbSession,
):
    return review_kyc(db, admin.user, user_id, body.decision)


# ---------------------------------------------------------
# USERS
# ---------------------------------------------------------

@router.get("/users", response_model=Page[AdminUserOut])
def list_users(
    admin: AdminUser,
    db: DbSession,
    q: Search = "",
    verification: Verification | None = None,
    page: PageNumber = 1,
):
    return admin_users.list_users(db, q, verification, page)


@router.get("/users/{user_id}", response_model=AdminUserDetailOut)
def get_user(user_id: UUID, admin: AdminUser, db: DbSession, client: Client):
    return admin_users.get_user(db, admin.user, user_id, client)


@router.get(
    "/users/{user_id}/transactions",
    response_model=Page[AdminTransactionOut],
)
def list_user_transactions(
    customer: Customer,
    db: DbSession,
    filters: TransactionQuery,
    page: PageNumber = 1,
):
    return admin_salaries.list_user_transactions(db, customer, filters, page)


@router.get(
    "/users/{user_id}/split-rules", response_model=Page[SplitRuleOut]
)
def list_user_rules(
    customer: Customer,
    db: DbSession,
    status: RuleStatus | None = None,
    page: PageNumber = 1,
):
    return split_rule_service.list_rules(db, customer, status, "", page)


@router.get("/users/{user_id}/splits", response_model=Page[SplitOut])
def list_user_splits(
    customer: Customer,
    db: DbSession,
    page: PageNumber = 1,
):
    return split_service.list_splits(db, customer, page)


@router.get(
    "/users/{user_id}/splits/{split_id}", response_model=SplitDetailOut
)
def get_user_split(
    split_id: UUID,
    customer: Customer,
    db: DbSession,
):
    return split_service.get_split(db, customer, split_id)


@router.get("/users/{user_id}/wallets", response_model=list[WalletOut])
def list_user_wallets(customer: Customer, db: DbSession):
    return wallet_service.list_wallets(db, customer)


@router.get(
    "/users/{user_id}/beneficiaries", response_model=Page[BeneficiaryOut]
)
def list_user_beneficiaries(
    customer: Customer,
    db: DbSession,
    page: PageNumber = 1,
):
    return beneficiary_service.list_beneficiaries(
        db, customer, "", None, page
    )


# ---------------------------------------------------------
# SALARY PAYMENTS
# ---------------------------------------------------------

@router.get("/salary-payments", response_model=Page[SalaryPaymentOut])
def list_salary_payments(
    admin: AdminUser,
    db: DbSession,
    filters: SalaryQuery,
    q: Search = "",
    page: PageNumber = 1,
):
    return admin_salaries.list_salary_payments(db, q, filters, page)


@router.get(
    "/salary-payments/{transaction_id}",
    response_model=SalaryPaymentDetailOut,
)
def get_salary_payment(
    transaction_id: UUID,
    admin: AdminUser,
    db: DbSession,
):
    return admin_salaries.get_salary_payment(db, transaction_id)


# ---------------------------------------------------------
# TEST PAY-INS
# ---------------------------------------------------------

@router.post("/pay-ins", response_model=PayInDetailOut, status_code=201)
def start_pay_in(
    body: PayInRequest,
    admin: AdminUser,
    db: DbSession,
    client: Client,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    return admin_pay_ins.start_pay_in(
        db, admin.user, body, idempotency_key, client
    )


@router.get("/pay-ins", response_model=Page[PayInOut])
def list_pay_ins(admin: AdminUser, db: DbSession, page: PageNumber = 1):
    return admin_pay_ins.list_pay_ins(db, page)


@router.get("/pay-ins/{pay_in_id}", response_model=PayInDetailOut)
def get_pay_in(pay_in_id: UUID, admin: AdminUser, db: DbSession):
    return admin_pay_ins.get_pay_in(db, pay_in_id)
