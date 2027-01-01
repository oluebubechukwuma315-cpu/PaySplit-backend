"""What an admin sees about users. Only reads.

A user's own pages use the same functions, so both show the same
numbers. Full account numbers and ID numbers never leave here.
"""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, Row, Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.clock import lagos_midnight, lagos_today
from app.core.errors import AppError
from app.db.pagination import PAGE_SIZE, fetch_page
from app.models.destination import Beneficiary
from app.models.kyc_verification import KycVerification
from app.models.salary import CollectionAccount, SalaryProfile
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.admin import (
    AdminKycOut,
    AdminUserDetailOut,
    AdminUserOut,
    BeneficiaryCardOut,
    MaskedAccountOut,
    PayInAllowedOut,
    PersonOut,
    UserCountsOut,
    Verification,
    WalletCardOut,
)
from app.schemas.common import Page
from app.services.audit import audit
from app.services.kyc import decided_at, decided_by, mask_id_number
from app.services.salary import get_salary_profile
from app.services.split_rule import active_rules
from app.services.wallet import list_wallets

# ---------------------------------------------------------
# WHO
# ---------------------------------------------------------

KYC_STATUS = func.coalesce(KycVerification.status, "not_started")

# Every user is in exactly one group, so the groups add up to everyone.
GROUPS: dict[Verification, ColumnElement[bool]] = {
    "verified": KYC_STATUS == "approved",
    "pending_review": KYC_STATUS == "pending_review",
    "unverified": KYC_STATUS.not_in(["approved", "pending_review"]),
}


def customers() -> Select:
    """Users with what the list needs to know. Admins aren't users."""
    return (
        select(User, KycVerification, CollectionAccount, SalaryProfile)
        .outerjoin(KycVerification, KycVerification.user_id == User.id)
        .outerjoin(CollectionAccount, CollectionAccount.user_id == User.id)
        .outerjoin(SalaryProfile, SalaryProfile.user_id == User.id)
        .where(User.role == "user")
    )


def find_customer_row(db: Session, user_id: UUID) -> Row:
    row = db.execute(customers().where(User.id == user_id)).one_or_none()
    if row is None:
        raise AppError(404, "user_not_found", "User not found.")
    return row


def find_customer(db: Session, user_id: UUID) -> User:
    return find_customer_row(db, user_id).User


def matches_person(search: str) -> ColumnElement[bool]:
    name = func.concat(User.first_name, " ", User.last_name)
    return or_(
        name.icontains(search, autoescape=True),
        User.email.icontains(search, autoescape=True),
    )


def build_person(user: User) -> PersonOut:
    return PersonOut(
        id=user.id,
        name=f"{user.first_name} {user.last_name}",
        email=user.email,
    )


# ---------------------------------------------------------
# LIST
# ---------------------------------------------------------

def why_no_pay_in(
    user: User,
    kyc: KycVerification | None,
    account: CollectionAccount | None,
) -> str | None:
    """Why this user can't get a test salary. None: they can."""
    if kyc is None or kyc.status != "approved":
        return "kyc_not_approved"
    if account is None:
        return "no_salary_account"
    if account.status != "active" or not user.is_active:
        return "account_inactive"
    return None


def salary_totals(
    db: Session,
    user_ids: list[UUID],
) -> dict[UUID, tuple[int, datetime]]:
    """For each user, all salary so far and when the last one came."""
    rows = db.execute(
        select(
            Transaction.user_id,
            func.sum(Transaction.amount),
            func.max(Transaction.completed_at),
        )
        .where(
            Transaction.user_id.in_(user_ids),
            Transaction.type == "salary_in",
            Transaction.status == "success",
        )
        .group_by(Transaction.user_id)
    )
    return {user_id: (int(total), last) for user_id, total, last in rows}


def build_users(db: Session, rows: Sequence[Row]) -> list[AdminUserOut]:
    totals = salary_totals(db, [row.User.id for row in rows])
    month_start = lagos_midnight(lagos_today().replace(day=1))
    users = []

    for user, kyc, account, profile in rows:
        total, last_paid_at = totals.get(user.id, (0, None))
        reason = why_no_pay_in(user, kyc, account)

        users.append(
            AdminUserOut(
                **build_person(user).model_dump(),
                country=user.country,
                joined_at=user.created_at,
                kyc_status=kyc.status if kyc else "not_started",
                kyc_id_type=kyc.id_type if kyc else None,
                salary_account=MaskedAccountOut(
                    status=account.status,
                    bank_name=account.bank_name,
                    account_number_masked=account.account_number_masked,
                )
                if account
                else None,
                total_received=total,
                monthly_salary=profile.monthly_salary if profile else None,
                payday=profile.payday if profile else None,
                paid_this_month=(
                    last_paid_at is not None and last_paid_at >= month_start
                ),
                pay_in=PayInAllowedOut(allowed=reason is None, reason=reason),
            )
        )

    return users


def newest_users(
    search: str = "",
    verification: Verification | None = None,
) -> Select:
    query = customers().order_by(User.created_at.desc(), User.id.desc())
    if verification:
        query = query.where(GROUPS[verification])
    if search:
        query = query.where(matches_person(search))
    return query


def list_users(
    db: Session,
    search: str,
    verification: Verification | None,
    page: int,
) -> Page[AdminUserOut]:
    rows, total = fetch_page(db, newest_users(search, verification), page)

    return Page(
        items=build_users(db, rows),
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def recent_users(db: Session, count: int) -> list[AdminUserOut]:
    return build_users(db, db.execute(newest_users().limit(count)).all())


def count_users(db: Session) -> UserCountsOut:
    counts = db.execute(
        customers().with_only_columns(
            func.count().label("total"),
            *(
                func.count().filter(condition).label(group)
                for group, condition in GROUPS.items()
            ),
            maintain_column_froms=True,
        )
    ).one()

    return UserCountsOut(
        **counts._mapping,
        verified_percent=counts.verified * 100 // max(counts.total, 1),
    )


# ---------------------------------------------------------
# ONE USER
# ---------------------------------------------------------

def build_kyc(verification: KycVerification | None) -> AdminKycOut:
    kyc = verification or KycVerification(status="not_started")
    names = [kyc.legal_first_name, kyc.legal_last_name]

    return AdminKycOut(
        status=kyc.status,
        id_type=kyc.id_type,
        id_number_masked=mask_id_number(kyc),
        legal_name=" ".join(name for name in names if name) or None,
        name_matches=kyc.name_matches,
        failure_reason=kyc.failure_reason,
        reviewed_by=decided_by(kyc),
        reviewed_at=decided_at(kyc),
    )


def get_user(
    db: Session,
    admin: User,
    user_id: UUID,
    client: ClientInfo,
) -> AdminUserDetailOut:
    """Everything about one user. Opening it is written down."""
    row = find_customer_row(db, user_id)
    user = row.User

    audit(db, "admin_viewed_user", admin, client, {"user_id": str(user.id)})
    db.commit()

    profile = get_salary_profile(db, user)
    wallets = list_wallets(db, user)
    beneficiaries, categories = db.execute(
        select(
            func.count(), func.count(Beneficiary.category.distinct())
        ).where(
            Beneficiary.user_id == user.id,
            Beneficiary.archived_at.is_(None),
        )
    ).one()

    return AdminUserDetailOut(
        **build_users(db, [row])[0].model_dump(),
        phone_number=user.phone_number,
        employer=profile.employer,
        next_expected_date=profile.next_expected_date,
        wallets=WalletCardOut(
            count=len(wallets),
            total_balance=sum(wallet.balance for wallet in wallets),
        ),
        beneficiaries=BeneficiaryCardOut(
            count=beneficiaries, categories=categories
        ),
        active_rules=len(active_rules(db, user)),
        kyc=build_kyc(row.KycVerification),
    )
