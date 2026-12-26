"""Divide a salary by the user's rules.

A split only writes to our own database. Wallet money moves at once.
Beneficiary money is set aside, and is sent to the bank separately.
"""

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.client import ClientInfo
from app.core.clock import lagos_midnight, lagos_today
from app.core.config import settings
from app.core.errors import AppError
from app.db.pagination import PAGE_SIZE, fetch_page
from app.models.destination import Beneficiary, Wallet
from app.models.ledger import LedgerAccount
from app.models.split import SplitAllocation, SplitExecution
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.models.user import User
from app.schemas.common import Page
from app.schemas.split import (
    PlannedRuleOut,
    SplitAllocationOut,
    SplitDetailOut,
    SplitOut,
    SplitPreviewOut,
)
from app.services.audit import audit
from app.services.kyc import is_kyc_approved
from app.services.ledger import (
    get_balance,
    get_or_create_account,
    new_reference,
    post_journal,
)
from app.services.messages import split_finished
from app.services.split_plan import Limits, Planned, plan_split
from app.services.split_rule import active_rules, percentage_text

logger = logging.getLogger(__name__)

Destinations = dict[UUID, Wallet | Beneficiary]


# ---------------------------------------------------------
# PLAN
# ---------------------------------------------------------

def destination_id(rule: SplitRule) -> UUID:
    return rule.wallet_id or rule.beneficiary_id


def load_destinations(
    db: Session,
    rules: list[SplitRule],
    lock: bool,
) -> Destinations:
    """The wallets and beneficiaries of these rules, without archived ones.

    Locked, none of them can be archived until the split is saved.
    """
    found = {}

    for model in (Wallet, Beneficiary):
        ids = [
            destination_id(rule)
            for rule in rules
            if rule.destination_type == model.__name__.lower()
        ]
        query = (
            select(model)
            .where(model.id.in_(ids), model.archived_at.is_(None))
            .order_by(model.id)
        )
        if lock:
            query = query.with_for_update(read=True).execution_options(
                populate_existing=True
            )
        found.update({row.id: row for row in db.scalars(query)})

    return found


def sent_today(db: Session, user: User) -> int:
    """Money sent to beneficiaries since midnight in Lagos."""
    return int(
        db.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.user_id == user.id,
                Transaction.type == "beneficiary_transfer",
                Transaction.status.not_in(["failed", "reversed"]),
                Transaction.created_at >= lagos_midnight(lagos_today()),
            )
        )
    )


def make_plan(
    db: Session,
    user: User,
    payin: Transaction,
    lock: bool = False,
) -> tuple[list[Planned], Destinations]:
    """The preview and the real split both come from here."""
    rules = active_rules(db, user)
    destinations = load_destinations(db, rules, lock)
    salary = get_or_create_account(db, "salary", user.id)

    plan = plan_split(
        rules=[rule for rule in rules if destination_id(rule) in destinations],
        salary=payin.amount,
        # Money left over from older salaries isn't touched.
        available=min(payin.amount, get_balance(db, salary)),
        limits=Limits(
            single=settings.tier1_single_transfer_limit,
            daily=settings.tier1_daily_outgoing_limit,
            already_sent_today=sent_today(db, user),
        ),
    )
    return plan, destinations


# ---------------------------------------------------------
# RUN
# ---------------------------------------------------------

def execution_status(statuses: list[str]) -> str:
    if "pending" in statuses:
        return "pending"
    if all(status == "success" for status in statuses):
        return "successful"
    if "success" in statuses:
        return "partially_completed"
    return "failed"


def find_execution(db: Session, payin_id: UUID) -> SplitExecution | None:
    return db.scalar(
        select(SplitExecution).where(SplitExecution.payin_id == payin_id)
    )


def give_up(db: Session, payin: Transaction, error: AppError) -> AppError:
    """Stop the worker from trying again. Run Now can still split it."""
    payin.auto_split_due = False
    db.commit()
    return error


def move_money(
    db: Session,
    user: User,
    planned: Planned,
    destination: Wallet | Beneficiary,
) -> Transaction:
    """To a wallet at once, or set aside for a beneficiary."""
    is_wallet = isinstance(destination, Wallet)

    transaction = Transaction(
        user_id=user.id,
        reference=new_reference(),
        type="wallet_allocation" if is_wallet else "beneficiary_transfer",
        status="success" if is_wallet else "pending",
        amount=planned.requested,
        description=planned.rule.name,
        category=destination.category,
        source_name="Salary account",
        destination_name=destination.name,
        wallet_id=destination.id if is_wallet else None,
        beneficiary_id=None if is_wallet else destination.id,
        completed_at=datetime.now(UTC) if is_wallet else None,
    )
    db.add(transaction)
    db.flush()

    if is_wallet:
        target = get_or_create_account(db, "wallet", user.id, destination.id)
    else:
        target = get_or_create_account(db, "payouts_in_transit")
        # The worker sends it.
        db.add(
            Transfer(
                transaction_id=transaction.id,
                beneficiary_id=destination.id,
                next_attempt_at=datetime.now(UTC),
            )
        )

    post_journal(
        db,
        transaction,
        "post",
        [
            (
                get_or_create_account(db, "salary", user.id),
                "debit",
                planned.requested,
            ),
            (target, "credit", planned.requested),
        ],
    )
    return transaction


def carry_out(
    db: Session,
    user: User,
    execution: SplitExecution,
    planned: Planned,
    destination: Wallet | Beneficiary,
) -> SplitAllocation:
    """Do what the plan says for one rule, and write down the result."""
    rule = planned.rule
    transaction = None

    if planned.skip_reason is None:
        transaction = move_money(db, user, planned, destination)

    status = transaction.status if transaction else "skipped"

    allocation = SplitAllocation(
        execution_id=execution.id,
        rule_id=rule.id,
        rule_name=rule.name,
        destination_type=rule.destination_type,
        destination_name=destination.name,
        method=rule.method,
        amount=rule.amount,
        percentage_bp=rule.percentage_bp,
        priority=rule.priority,
        requested_amount=planned.requested,
        available_amount=planned.available,
        actual_amount=planned.requested if status == "success" else 0,
        status=status,
        reason=planned.skip_reason,
        transaction_id=transaction.id if transaction else None,
    )
    db.add(allocation)
    return allocation


def run_split(
    db: Session,
    payin_id: UUID,
    trigger: str,
    client: ClientInfo | None = None,
) -> tuple[SplitExecution, bool]:
    """Split this salary once. Returns the split, and whether it's new.

    All of it is saved, or none of it. Safe to call many times.
    """
    payin = db.get(Transaction, payin_id)
    if payin is None or (payin.type, payin.status) != ("salary_in", "success"):
        raise AppError(404, "payin_not_found", "Salary payment not found.")

    user = db.get(User, payin.user_id)

    # Another split or move for this user waits here until we commit.
    salary = get_or_create_account(db, "salary", user.id)
    db.execute(
        select(LedgerAccount.id)
        .where(LedgerAccount.id == salary.id)
        .with_for_update()
    )
    # Things may have changed while we waited.
    db.refresh(payin)

    execution = find_execution(db, payin.id)
    if execution is not None:
        return execution, False

    if trigger == "auto" and not payin.auto_split_due:
        raise AppError(
            409, "split_not_due", "This salary is waiting for Run Now."
        )

    if not is_kyc_approved(db, user):
        raise give_up(
            db,
            payin,
            AppError(403, "kyc_required", "Complete identity verification."),
        )

    plan, destinations = make_plan(db, user, payin, lock=True)
    if not plan:
        raise give_up(db, payin, no_active_rules())

    execution = SplitExecution(
        user_id=user.id,
        payin_id=payin.id,
        trigger=trigger,
        salary_amount=payin.amount,
    )
    db.add(execution)

    try:
        db.flush()
    except IntegrityError:
        # Someone else split it first. The database refused a second one.
        db.rollback()
        execution = find_execution(db, payin_id)
        if execution is None:
            raise
        return execution, False

    allocations = [
        carry_out(
            db,
            user,
            execution,
            planned,
            destinations[destination_id(planned.rule)],
        )
        for planned in plan
    ]

    execution.status = execution_status([a.status for a in allocations])
    if execution.status != "pending":
        execution.completed_at = datetime.now(UTC)
        split_finished(db, user, execution, allocations)

    payin.auto_split_due = False
    audit(db, "split_executed", user, client or ClientInfo())
    db.commit()

    return execution, True


# ---------------------------------------------------------
# AUTOMATIC SPLITS
# ---------------------------------------------------------

def split_if_due(db: Session, payin: Transaction | None) -> None:
    """Split a salary that has just arrived. Never raises.

    The salary is already saved. If the split breaks, the worker tries
    again, so whoever told us about the salary needn't know.
    """
    # A repeated webhook must not split a salary that waits for Run Now.
    if payin is None or not payin.auto_split_due:
        return

    reference = payin.reference
    try:
        run_split(db, payin.id, "auto")
    except AppError as exc:
        db.rollback()
        logger.info("Not split: payin=%s reason=%s", reference, exc.code)
    except Exception:
        db.rollback()
        logger.exception("Split failed: payin=%s", reference)


def split_due_payins(
    new_session: sessionmaker,
    older_than: timedelta = timedelta(minutes=1),
) -> None:
    """Split salaries that were recorded but never split.

    That happens if the server stops between the two. They must be a
    minute old, so the webhook gets to go first.
    """
    with new_session() as db:
        payin_ids = db.scalars(
            select(Transaction.id)
            .where(
                Transaction.auto_split_due,
                Transaction.created_at <= datetime.now(UTC) - older_than,
            )
            .order_by(Transaction.created_at)
        ).all()

    for payin_id in payin_ids:
        # Its own session, so one bad salary can't stop the others.
        with new_session() as db:
            split_if_due(db, db.get(Transaction, payin_id))


# ---------------------------------------------------------
# RUN NOW
# ---------------------------------------------------------

def no_active_rules() -> AppError:
    return AppError(409, "no_active_rules", "You have no active split rules.")


def waiting_payins(user: User) -> Select:
    """This user's salaries with no split yet, oldest first."""
    return (
        select(Transaction)
        .outerjoin(SplitExecution, SplitExecution.payin_id == Transaction.id)
        .where(
            Transaction.user_id == user.id,
            Transaction.type == "salary_in",
            Transaction.status == "success",
            SplitExecution.id.is_(None),
        )
        .order_by(Transaction.created_at, Transaction.id)
    )


def preview_split(db: Session, user: User) -> SplitPreviewOut:
    """What Run Now would do. Moves nothing."""
    waiting = db.scalars(waiting_payins(user)).all()
    if not waiting:
        raise AppError(404, "nothing_to_split", "No salary is waiting.")

    payin = waiting[0]
    plan, destinations = make_plan(db, user, payin)
    if not plan:
        raise no_active_rules()

    used = sum(p.requested for p in plan if p.skip_reason is None)

    return SplitPreviewOut(
        payin_id=payin.id,
        salary_amount=payin.amount,
        received_at=payin.completed_at,
        rules=[
            PlannedRuleOut(
                rule_id=planned.rule.id,
                rule_name=planned.rule.name,
                destination_type=planned.rule.destination_type,
                destination_name=destinations[
                    destination_id(planned.rule)
                ].name,
                method=planned.rule.method,
                amount=planned.rule.amount,
                percentage=percentage_text(planned.rule.percentage_bp),
                priority=planned.rule.priority,
                requested_amount=planned.requested,
                available_amount=planned.available,
                reason=planned.skip_reason,
            )
            for planned in plan
        ],
        remaining=payin.amount - used,
        more_waiting=len(waiting) - 1,
    )


def run_now(
    db: Session,
    user: User,
    payin_id: UUID,
    client: ClientInfo,
) -> tuple[SplitDetailOut, bool]:
    """Split one of this user's salaries, because they asked."""
    payin = db.get(Transaction, payin_id)
    if payin is None or payin.user_id != user.id:
        raise AppError(404, "payin_not_found", "Salary payment not found.")

    execution, created = run_split(db, payin_id, "manual", client)
    return get_split(db, user, execution.id), created


# ---------------------------------------------------------
# HISTORY
# ---------------------------------------------------------

def get_totals(
    db: Session,
    execution_ids: list[UUID],
) -> dict[UUID, dict[str, int]]:
    """For each split, what went to wallets and to beneficiaries."""
    totals = defaultdict(dict)
    rows = db.execute(
        select(
            SplitAllocation.execution_id,
            SplitAllocation.destination_type,
            func.sum(SplitAllocation.requested_amount),
        )
        .where(
            SplitAllocation.execution_id.in_(execution_ids),
            SplitAllocation.status.in_(["success", "pending"]),
        )
        .group_by(
            SplitAllocation.execution_id,
            SplitAllocation.destination_type,
        )
    )
    for execution_id, destination_type, total in rows:
        totals[execution_id][destination_type] = int(total)

    return totals


def build_split(execution: SplitExecution, totals: dict[str, int]) -> SplitOut:
    to_wallets = totals.get("wallet", 0)
    to_beneficiaries = totals.get("beneficiary", 0)

    return SplitOut(
        id=execution.id,
        payin_id=execution.payin_id,
        trigger=execution.trigger,
        status=execution.status,
        salary_amount=execution.salary_amount,
        to_wallets=to_wallets,
        to_beneficiaries=to_beneficiaries,
        remaining=execution.salary_amount - to_wallets - to_beneficiaries,
        created_at=execution.created_at,
        completed_at=execution.completed_at,
    )


def build_allocation(allocation: SplitAllocation) -> SplitAllocationOut:
    return SplitAllocationOut(
        id=allocation.id,
        rule_id=allocation.rule_id,
        rule_name=allocation.rule_name,
        destination_type=allocation.destination_type,
        destination_name=allocation.destination_name,
        method=allocation.method,
        amount=allocation.amount,
        percentage=percentage_text(allocation.percentage_bp),
        priority=allocation.priority,
        requested_amount=allocation.requested_amount,
        available_amount=allocation.available_amount,
        actual_amount=allocation.actual_amount,
        status=allocation.status,
        reason=allocation.reason,
        transaction_id=allocation.transaction_id,
    )


def list_splits(db: Session, user: User, page: int) -> Page[SplitOut]:
    rows, total = fetch_page(
        db,
        select(SplitExecution)
        .where(SplitExecution.user_id == user.id)
        .order_by(SplitExecution.created_at.desc(), SplitExecution.id),
        page,
    )
    executions = [execution for (execution,) in rows]
    totals = get_totals(db, [execution.id for execution in executions])

    return Page(
        items=[
            build_split(execution, totals.get(execution.id, {}))
            for execution in executions
        ],
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def get_split(db: Session, user: User, split_id: UUID) -> SplitDetailOut:
    execution = db.scalar(
        select(SplitExecution).where(
            SplitExecution.id == split_id,
            SplitExecution.user_id == user.id,
        )
    )
    if execution is None:
        raise AppError(404, "split_not_found", "Split not found.")

    # In the order the rules ran.
    allocations = db.scalars(
        select(SplitAllocation)
        .join(SplitRule, SplitRule.id == SplitAllocation.rule_id)
        .where(SplitAllocation.execution_id == execution.id)
        .order_by(
            SplitAllocation.priority,
            SplitRule.created_at,
            SplitRule.id,
        )
    ).all()
    totals = get_totals(db, [execution.id]).get(execution.id, {})

    return SplitDetailOut(
        **build_split(execution, totals).model_dump(),
        allocations=[build_allocation(a) for a in allocations],
    )
