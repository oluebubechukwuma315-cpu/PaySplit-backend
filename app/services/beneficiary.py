from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.errors import AppError
from app.core.limiter import allow_account_lookup
from app.db.pagination import PAGE_SIZE, fetch_page
from app.integrations.payments import get_payment_provider
from app.integrations.payments.base import (
    Bank,
    PaymentProviderError,
    PaymentRejected,
)
from app.models.destination import Beneficiary
from app.models.salary import CollectionAccount
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.beneficiary import (
    BeneficiaryCreateRequest,
    BeneficiaryDetailOut,
    BeneficiaryOut,
    BeneficiaryUpdateRequest,
)
from app.schemas.common import Page
from app.services.audit import audit
from app.services.collection_account import provider_unavailable
from app.services.salary import get_salary_profile
from app.services.split_rule import (
    build_brief,
    find_rule_of,
    refuse_if_ruled,
)

# ---------------------------------------------------------
# HELPERS
# ---------------------------------------------------------

def find_beneficiary(
    db: Session,
    user: User,
    beneficiary_id: UUID,
    lock: bool = False,
) -> Beneficiary:
    """This user's beneficiary, or 404. Archived ones count as gone."""
    query = select(Beneficiary).where(
        Beneficiary.id == beneficiary_id,
        Beneficiary.user_id == user.id,
        Beneficiary.archived_at.is_(None),
    )
    if lock:
        # populate_existing: use what's in the row now, not what we read
        # before waiting for the lock.
        query = query.with_for_update().execution_options(
            populate_existing=True
        )

    beneficiary = db.scalar(query)
    if beneficiary is None:
        raise AppError(404, "beneficiary_not_found", "Beneficiary not found.")

    return beneficiary


def build_beneficiary(
    beneficiary: Beneficiary,
    rule_status: str | None,
    next_salary: date | None,
) -> BeneficiaryOut:
    return BeneficiaryOut(
        id=beneficiary.id,
        name=beneficiary.name,
        category=beneficiary.category,
        bank_code=beneficiary.bank_code,
        bank_name=beneficiary.bank_name,
        account_name=beneficiary.account_name,
        account_number_masked=beneficiary.account_number_masked,
        narration=beneficiary.narration,
        next_split_date=next_salary if rule_status == "active" else None,
        created_at=beneficiary.created_at,
    )


def build_beneficiary_detail(
    db: Session,
    user: User,
    beneficiary: Beneficiary,
) -> BeneficiaryDetailOut:
    rule = find_rule_of(db, beneficiary)
    summary = build_beneficiary(
        beneficiary,
        rule.status if rule else None,
        get_salary_profile(db, user).next_expected_date,
    )

    return BeneficiaryDetailOut(
        **summary.model_dump(),
        account_number=beneficiary.account_number,
        rule=build_brief(rule) if rule else None,
    )


def commit_or_refuse_duplicate(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise AppError(
            409,
            "beneficiary_exists",
            "You've already added this bank account.",
        ) from None


# ---------------------------------------------------------
# BANKS AND ACCOUNT LOOKUP
# ---------------------------------------------------------

def list_banks() -> list[Bank]:
    try:
        return get_payment_provider().list_banks()
    except (PaymentProviderError, PaymentRejected):
        raise provider_unavailable() from None


def find_bank(bank_code: str) -> Bank:
    for bank in list_banks():
        if bank.code == bank_code:
            return bank

    raise AppError(422, "unknown_bank", "Choose a bank from the list.")


def look_up_account(user: User, bank_code: str, account_number: str) -> str:
    """Ask the bank whose account this is."""
    # Each lookup reveals a name, so nobody may do thousands of them.
    if not allow_account_lookup(user.id):
        raise AppError(
            429,
            "rate_limited",
            "Too many requests. Please try again later.",
        )

    try:
        account_name = get_payment_provider().resolve_account(
            account_number,
            bank_code,
        )
    except (PaymentProviderError, PaymentRejected):
        raise provider_unavailable() from None

    if not account_name:
        raise AppError(
            422,
            "account_not_found",
            "Check the bank and account number.",
        )

    return account_name[:150]


def look_up_account_name(
    user: User,
    bank_code: str,
    account_number: str,
) -> str:
    find_bank(bank_code)
    return look_up_account(user, bank_code, account_number)


def check_account(
    db: Session,
    user: User,
    bank_code: str,
    account_number: str,
) -> dict[str, str]:
    """Everything we store about a bank account, fresh from the bank."""
    bank = find_bank(bank_code)

    own_number = db.scalar(
        select(CollectionAccount.account_number).where(
            CollectionAccount.user_id == user.id
        )
    )
    if account_number == own_number:
        raise AppError(
            422,
            "own_account",
            "This is your own PaySplit salary account.",
        )

    return {
        "bank_code": bank.code,
        "bank_name": bank.name,
        "account_number": account_number,
        "account_name": look_up_account(user, bank_code, account_number),
    }


# ---------------------------------------------------------
# CREATE, READ, EDIT, ARCHIVE
# ---------------------------------------------------------

def create_beneficiary(
    db: Session,
    user: User,
    data: BeneficiaryCreateRequest,
    client: ClientInfo,
) -> BeneficiaryDetailOut:
    account = check_account(db, user, data.bank_code, data.account_number)

    beneficiary = Beneficiary(
        user_id=user.id,
        name=data.name or account["account_name"],
        category=data.category,
        narration=data.narration,
        **account,
    )
    db.add(beneficiary)
    audit(db, "beneficiary_added", user, client)
    commit_or_refuse_duplicate(db)

    return build_beneficiary_detail(db, user, beneficiary)


def get_beneficiary(
    db: Session,
    user: User,
    beneficiary_id: UUID,
) -> BeneficiaryDetailOut:
    return build_beneficiary_detail(
        db, user, find_beneficiary(db, user, beneficiary_id)
    )


def list_beneficiaries(
    db: Session,
    user: User,
    search: str,
    rule_status: str | None,
    page: int,
) -> Page[BeneficiaryOut]:
    query = (
        select(Beneficiary, SplitRule.status)
        # There's never more than one rule, so no beneficiary repeats.
        .outerjoin(
            SplitRule,
            and_(
                SplitRule.beneficiary_id == Beneficiary.id,
                SplitRule.deleted_at.is_(None),
            ),
        )
        .where(
            Beneficiary.user_id == user.id,
            Beneficiary.archived_at.is_(None),
        )
        .order_by(Beneficiary.created_at.desc(), Beneficiary.id)
    )
    if rule_status:
        query = query.where(SplitRule.status == rule_status)
    if search:
        query = query.where(
            or_(
                Beneficiary.name.icontains(search, autoescape=True),
                Beneficiary.account_name.icontains(search, autoescape=True),
                Beneficiary.bank_name.icontains(search, autoescape=True),
            )
        )

    rows, total = fetch_page(db, query, page)
    next_salary = get_salary_profile(db, user).next_expected_date

    return Page(
        items=[
            build_beneficiary(beneficiary, status, next_salary)
            for beneficiary, status in rows
        ],
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def update_beneficiary(
    db: Session,
    user: User,
    beneficiary_id: UUID,
    data: BeneficiaryUpdateRequest,
    client: ClientInfo,
) -> BeneficiaryDetailOut:
    changes = data.model_dump(exclude_unset=True)
    current = find_beneficiary(db, user, beneficiary_id)

    old_account = (current.bank_code, current.account_number)
    new_account = (
        changes.pop("bank_code", current.bank_code),
        changes.pop("account_number", current.account_number),
    )

    # Ask the bank before locking, so nothing waits for Paystack.
    account = None
    if new_account != old_account:
        account = check_account(db, user, *new_account)

    beneficiary = find_beneficiary(db, user, beneficiary_id, lock=True)
    named_after_account = beneficiary.name == beneficiary.account_name

    if account is not None:
        for field, value in account.items():
            setattr(beneficiary, field, value)
        # Without this, money would still go to the old account.
        beneficiary.provider_recipient_code = None

    for field, value in changes.items():
        setattr(beneficiary, field, value)

    # Nobody chose this name, so it follows the account.
    if changes.get("name") is None and ("name" in changes or named_after_account):
        beneficiary.name = beneficiary.account_name

    audit(db, "beneficiary_updated", user, client)
    commit_or_refuse_duplicate(db)

    return build_beneficiary_detail(db, user, beneficiary)


def archive_beneficiary(
    db: Session,
    user: User,
    beneficiary_id: UUID,
    client: ClientInfo,
) -> None:
    beneficiary = find_beneficiary(db, user, beneficiary_id, lock=True)

    refuse_if_ruled(db, beneficiary)

    on_the_way = db.scalar(
        select(Transaction.id)
        .where(
            Transaction.beneficiary_id == beneficiary.id,
            Transaction.status.in_(["pending", "retrying"]),
        )
        .limit(1)
    )
    if on_the_way is not None:
        raise AppError(
            409,
            "transfer_in_progress",
            "Money is still on its way to this account. Try again later.",
        )

    beneficiary.archived_at = datetime.now(UTC)
    audit(db, "beneficiary_archived", user, client)
    db.commit()
