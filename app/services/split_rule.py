from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.clock import lagos_midnight, lagos_today
from app.core.errors import AppError
from app.db.pagination import PAGE_SIZE, fetch_page
from app.models.destination import Beneficiary, Wallet
from app.models.salary import SalaryProfile
from app.models.split import SplitAllocation, SplitExecution
from app.models.split_rule import SplitRule
from app.models.user import User
from app.schemas.common import Page
from app.schemas.split_rule import (
    DestinationOut,
    SplitRuleBriefOut,
    SplitRuleCreateRequest,
    SplitRuleOut,
    SplitRuleSummaryOut,
    SplitRuleUpdateRequest,
    SummarySegmentOut,
)
from app.services.audit import audit
from app.services.split_plan import requested_amount

# 100%, in hundredths of a percent.
WHOLE_SALARY = 10_000


# ---------------------------------------------------------
# HELPERS
# ---------------------------------------------------------

def percentage_text(percentage_bp: int | None) -> str | None:
    """1250 becomes "12.5", and 10000 becomes "100"."""
    if percentage_bp is None:
        return None

    whole, hundredths = divmod(percentage_bp, 100)
    return f"{whole}.{hundredths:02d}".rstrip("0").rstrip(".")


def build_brief(rule: SplitRule) -> SplitRuleBriefOut:
    return SplitRuleBriefOut(
        id=rule.id,
        name=rule.name,
        status=rule.status,
        method=rule.method,
        amount=rule.amount,
        percentage=percentage_text(rule.percentage_bp),
        priority=rule.priority,
    )


def build_rule(
    rule: SplitRule,
    wallet: Wallet | None,
    beneficiary: Beneficiary | None,
    allocated_this_month: int,
) -> SplitRuleOut:
    if wallet is not None:
        destination = DestinationOut(
            type="wallet",
            id=wallet.id,
            name=wallet.name,
            detail=wallet.category,
        )
    else:
        destination = DestinationOut(
            type="beneficiary",
            id=beneficiary.id,
            name=beneficiary.name,
            detail=beneficiary.bank_name,
        )

    return SplitRuleOut(
        **build_brief(rule).model_dump(),
        destination=destination,
        allocated_this_month=allocated_this_month,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


def rules_with_destinations(user: User) -> Select:
    """This user's rules, in the order they run."""
    return (
        select(SplitRule, Wallet, Beneficiary)
        .outerjoin(Wallet, Wallet.id == SplitRule.wallet_id)
        .outerjoin(Beneficiary, Beneficiary.id == SplitRule.beneficiary_id)
        .where(SplitRule.user_id == user.id, SplitRule.deleted_at.is_(None))
        .order_by(SplitRule.priority, SplitRule.created_at, SplitRule.id)
    )


def active_rules(db: Session, user: User) -> list[SplitRule]:
    """The rules the next salary will follow, in the order they run."""
    query = (
        rules_with_destinations(user)
        .where(SplitRule.status == "active")
        # Read again, even if this session has seen these rules before.
        .execution_options(populate_existing=True)
    )
    return list(db.scalars(query))


def allocated_this_month(
    db: Session,
    rule_ids: list[UUID],
) -> dict[UUID, int]:
    """What each rule has sent, or is sending, this month in Lagos."""
    month_start = lagos_midnight(lagos_today().replace(day=1))
    rows = db.execute(
        select(
            SplitAllocation.rule_id,
            func.sum(SplitAllocation.requested_amount),
        )
        .join(
            SplitExecution,
            SplitExecution.id == SplitAllocation.execution_id,
        )
        .where(
            SplitAllocation.rule_id.in_(rule_ids),
            SplitAllocation.status.in_(["success", "pending"]),
            SplitExecution.created_at >= month_start,
        )
        .group_by(SplitAllocation.rule_id)
    )
    return {rule_id: int(total) for rule_id, total in rows}


def find_rule(db: Session, user: User, rule_id: UUID) -> SplitRule:
    """This user's rule, or 404. Deleted ones count as gone."""
    rule = db.scalar(
        select(SplitRule).where(
            SplitRule.id == rule_id,
            SplitRule.user_id == user.id,
            SplitRule.deleted_at.is_(None),
        )
    )
    if rule is None:
        raise AppError(404, "split_rule_not_found", "Split rule not found.")

    return rule


def find_rule_to_change(db: Session, user: User, rule_id: UUID) -> SplitRule:
    """Lock the user first, so their rules change one at a time.

    Without this, two rules of 60% and 50% could be activated together,
    each believing it's the only one.
    """
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    return find_rule(db, user, rule_id)


def find_rule_of(
    db: Session,
    destination: Wallet | Beneficiary,
) -> SplitRule | None:
    column = (
        SplitRule.wallet_id
        if isinstance(destination, Wallet)
        else SplitRule.beneficiary_id
    )
    return db.scalar(
        select(SplitRule).where(
            column == destination.id,
            SplitRule.deleted_at.is_(None),
        )
    )


def refuse_if_ruled(db: Session, destination: Wallet | Beneficiary) -> None:
    """A rule must never quietly start pointing somewhere else."""
    if find_rule_of(db, destination) is not None:
        raise AppError(409, "has_split_rule", "Delete its split rule first.")


def check_total_percentage(db: Session, user: User, rule: SplitRule) -> None:
    """All active percentages, with this rule, can't pass 100%."""
    others = db.scalar(
        select(func.coalesce(func.sum(SplitRule.percentage_bp), 0)).where(
            SplitRule.user_id == user.id,
            SplitRule.status == "active",
            SplitRule.deleted_at.is_(None),
            SplitRule.id != rule.id,
        )
    )

    if others + (rule.percentage_bp or 0) > WHOLE_SALARY:
        raise AppError(
            409,
            "over_allocated",
            "Your active rules would use more than 100% of your salary.",
        )


# ---------------------------------------------------------
# CREATE AND READ
# ---------------------------------------------------------

def find_destination(
    db: Session,
    user: User,
    destination_type: str,
    destination_id: UUID,
) -> Wallet | Beneficiary:
    model = Wallet if destination_type == "wallet" else Beneficiary

    # Locked, so it can't be archived before the rule is saved.
    destination = db.scalar(
        select(model)
        .where(
            model.id == destination_id,
            model.user_id == user.id,
            model.archived_at.is_(None),
        )
        .with_for_update()
    )
    if destination is None:
        raise AppError(
            404,
            "destination_not_found",
            "Wallet or beneficiary not found.",
        )

    return destination


def percentage_to_bp(percentage) -> int | None:
    return None if percentage is None else int(percentage * 100)


def create_rule(
    db: Session,
    user: User,
    data: SplitRuleCreateRequest,
    client: ClientInfo,
) -> SplitRuleOut:
    destination = find_destination(
        db, user, data.destination_type, data.destination_id
    )
    is_wallet = data.destination_type == "wallet"

    rule = SplitRule(
        user_id=user.id,
        name=data.name,
        destination_type=data.destination_type,
        wallet_id=destination.id if is_wallet else None,
        beneficiary_id=None if is_wallet else destination.id,
        method=data.method,
        amount=data.amount,
        percentage_bp=percentage_to_bp(data.percentage),
        priority=data.priority,
    )
    db.add(rule)
    audit(db, "split_rule_created", user, client)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise AppError(
            409,
            "rule_exists",
            "This wallet or beneficiary already has a split rule.",
        ) from None

    return get_rule(db, user, rule.id)


def get_rule(db: Session, user: User, rule_id: UUID) -> SplitRuleOut:
    row = db.execute(
        rules_with_destinations(user).where(SplitRule.id == rule_id)
    ).one_or_none()

    if row is None:
        raise AppError(404, "split_rule_not_found", "Split rule not found.")

    allocated = allocated_this_month(db, [rule_id])
    return build_rule(*row, allocated.get(rule_id, 0))


def list_rules(
    db: Session,
    user: User,
    status: str | None,
    search: str,
    page: int,
) -> Page[SplitRuleOut]:
    query = rules_with_destinations(user)

    if status:
        query = query.where(SplitRule.status == status)
    if search:
        query = query.where(
            or_(
                SplitRule.name.icontains(search, autoescape=True),
                Wallet.name.icontains(search, autoescape=True),
                Beneficiary.name.icontains(search, autoescape=True),
            )
        )

    rows, total = fetch_page(db, query, page)
    allocated = allocated_this_month(db, [rule.id for rule, *_ in rows])

    return Page(
        items=[
            build_rule(*row, allocated.get(row.SplitRule.id, 0))
            for row in rows
        ],
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def get_summary(db: Session, user: User) -> SplitRuleSummaryOut:
    """What the active rules would do with the salary the user told us."""
    profile = db.get(SalaryProfile, user.id)
    salary = profile.monthly_salary if profile else None

    if salary is None:
        return SplitRuleSummaryOut(
            monthly_salary=None,
            total_allocated=None,
            allocated_percent=None,
            remaining=None,
            segments=[],
            warnings=[],
        )

    segments = [
        SummarySegmentOut(
            rule_id=rule.id,
            name=rule.name,
            amount=requested_amount(rule, salary),
        )
        for rule in active_rules(db, user)
    ]
    total = sum(segment.amount for segment in segments)

    return SplitRuleSummaryOut(
        monthly_salary=salary,
        total_allocated=total,
        allocated_percent=total * 100 // salary,
        remaining=max(0, salary - total),
        segments=segments,
        warnings=["exceeds_salary"] if total > salary else [],
    )


# ---------------------------------------------------------
# EDIT AND DELETE
# ---------------------------------------------------------

def update_rule(
    db: Session,
    user: User,
    rule_id: UUID,
    data: SplitRuleUpdateRequest,
    client: ClientInfo,
) -> SplitRuleOut:
    rule = find_rule_to_change(db, user, rule_id)

    if data.name is not None:
        rule.name = data.name
    if data.priority is not None:
        rule.priority = data.priority
    if data.method is not None:
        rule.method = data.method
        rule.amount = data.amount
        rule.percentage_bp = percentage_to_bp(data.percentage)

    if rule.status == "active":
        check_total_percentage(db, user, rule)

    audit(db, "split_rule_updated", user, client)
    db.commit()

    return get_rule(db, user, rule_id)


def delete_rule(
    db: Session,
    user: User,
    rule_id: UUID,
    client: ClientInfo,
) -> None:
    rule = find_rule_to_change(db, user, rule_id)

    rule.deleted_at = datetime.now(UTC)
    audit(db, "split_rule_deleted", user, client)
    db.commit()


# ---------------------------------------------------------
# TURN ON AND OFF
# ---------------------------------------------------------

def change_status(
    db: Session,
    user: User,
    rule_id: UUID,
    client: ClientInfo,
    allowed_from: str,
    to: str,
    action: str,
) -> SplitRuleOut:
    rule = find_rule_to_change(db, user, rule_id)

    # A second tap changes nothing.
    if rule.status == to:
        return get_rule(db, user, rule_id)

    if rule.status != allowed_from:
        raise AppError(
            409,
            "invalid_rule_status",
            f"You can't do this to a rule that is {rule.status}.",
        )

    if to == "active":
        check_total_percentage(db, user, rule)
        rule.activated_at = datetime.now(UTC)

    rule.status = to
    audit(db, action, user, client)
    db.commit()

    return get_rule(db, user, rule_id)


def activate_rule(
    db: Session,
    user: User,
    rule_id: UUID,
    client: ClientInfo,
) -> SplitRuleOut:
    return change_status(
        db, user, rule_id, client,
        allowed_from="draft",
        to="active",
        action="split_rule_activated",
    )


def pause_rule(
    db: Session,
    user: User,
    rule_id: UUID,
    client: ClientInfo,
) -> SplitRuleOut:
    return change_status(
        db, user, rule_id, client,
        allowed_from="active",
        to="paused",
        action="split_rule_paused",
    )


def resume_rule(
    db: Session,
    user: User,
    rule_id: UUID,
    client: ClientInfo,
) -> SplitRuleOut:
    return change_status(
        db, user, rule_id, client,
        allowed_from="paused",
        to="active",
        action="split_rule_resumed",
    )
