"""Send money to beneficiaries' banks, and never pay twice.

Only the worker sends. Three rules keep it safe:

1. A transfer always keeps the same reference.
2. We write down that we're about to send it before we do.
3. If we aren't sure what happened, we ask. We never guess.
"""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.client import ClientInfo
from app.integrations.payments import get_payment_provider
from app.integrations.payments.base import (
    PaymentProviderError,
    PaymentRejected,
    ProviderTransfer,
)
from app.models.destination import Beneficiary
from app.models.split import SplitAllocation, SplitExecution
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.models.user import User
from app.services.audit import audit
from app.services.auth import send_if_due
from app.services.ledger import get_or_create_account, post_journal
from app.services.messages import (
    split_finished,
    transfer_delayed,
    transfer_not_paid,
    transfer_paid,
)
from app.services.splits import execution_status

logger = logging.getLogger(__name__)

UNFINISHED = ("pending", "retrying")

# What Paystack can say about a transfer.
ON_ITS_WAY = {"pending", "received", "otp"}
NOT_PAID = {"failed", "rejected", "blocked", "abandoned", "reversed"}

# So one busy payday doesn't keep the worker's other jobs waiting.
MAX_PER_RUN = 50

# Nobody else takes a transfer for this long after a worker picks it.
RESERVED_FOR = timedelta(minutes=5)

# While Paystack says it's on its way. Usually a webhook comes first.
ASK_AGAIN_AFTER = timedelta(hours=1)

# After the first, second, third and every later failure.
RETRY_AFTER = [timedelta(minutes=m) for m in (1, 5, 15, 60)]

GIVE_UP_AFTER = timedelta(hours=24)

# A transfer sent moments ago may not show up at Paystack yet.
SURELY_VISIBLE_AFTER = timedelta(hours=1)


# ---------------------------------------------------------
# FINISH A TRANSFER
# ---------------------------------------------------------

def lock_transfer(
    db: Session,
    reference: str,
) -> tuple[Transaction, Transfer] | None:
    """Every change to a transfer's status starts here.

    A webhook and the worker may both hear about it at the same moment.
    Whoever comes second sees what the first one did.
    """
    transaction = db.scalar(
        select(Transaction)
        .where(
            Transaction.reference == reference,
            Transaction.type == "beneficiary_transfer",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if transaction is None:
        return None

    transfer = db.scalars(
        select(Transfer)
        .where(Transfer.transaction_id == transaction.id)
        .execution_options(populate_existing=True)
    ).one()
    return transaction, transfer


def update_split(
    db: Session,
    transaction: Transaction,
    paid: bool,
) -> None:
    """Tell the split how one of its transfers ended."""
    execution = db.scalar(
        select(SplitExecution)
        .join(SplitAllocation)
        .where(SplitAllocation.transaction_id == transaction.id)
        # Without this lock, two transfers finishing together would each
        # see the other as pending, and the split would never finish.
        .with_for_update(of=SplitExecution)
        .execution_options(populate_existing=True)
    )
    if execution is None:
        return

    allocations = db.scalars(
        select(SplitAllocation)
        .where(SplitAllocation.execution_id == execution.id)
        .execution_options(populate_existing=True)
    ).all()

    for allocation in allocations:
        if allocation.transaction_id == transaction.id:
            allocation.status = "success" if paid else "failed"
            allocation.actual_amount = transaction.amount if paid else 0
            allocation.reason = transaction.failure_reason

    execution.status = execution_status([a.status for a in allocations])
    if execution.status != "pending" and execution.completed_at is None:
        execution.completed_at = datetime.now(UTC)
        user = db.get(User, execution.user_id)
        split_finished(db, user, execution, allocations)


def finish(
    db: Session,
    transaction: Transaction,
    transfer: Transfer,
    status: str,
    reason: str | None = None,
    fee: int = 0,
) -> None:
    """Move the money in the ledger and close the transfer.

    The transaction must be locked. success, failed or reversed.
    """
    transaction.status = status
    transaction.failure_reason = reason
    if transaction.completed_at is None:
        transaction.completed_at = datetime.now(UTC)

    transfer.next_attempt_at = None
    if status == "success":
        transfer.last_error = None

    update_split(db, transaction, paid=status == "success")

    in_transit = get_or_create_account(db, "payouts_in_transit")
    held = get_or_create_account(db, "provider_balance")
    salary = get_or_create_account(db, "salary", transaction.user_id)
    amount = transaction.amount

    if status == "success":
        kind = "settle"
        lines = [(in_transit, "debit", amount), (held, "credit", amount)]
        # PaySplit pays the fee, so it never touches the user's salary.
        if fee > 0:
            fees = get_or_create_account(db, "provider_fees")
            lines += [(fees, "debit", fee), (held, "credit", fee)]
    elif status == "failed":
        kind = "return"
        lines = [(in_transit, "debit", amount), (salary, "credit", amount)]
    else:
        kind = "reverse"
        lines = [(held, "debit", amount), (salary, "credit", amount)]

    post_journal(db, transaction, kind, lines)

    action = "succeeded" if status == "success" else status
    audit_transfer(db, transaction, f"transfer_{action}")

    user = db.get(User, transaction.user_id)
    if status == "success":
        email = transfer_paid(db, user, transaction, transfer)
    else:
        email = transfer_not_paid(db, user, transaction)

    db.commit()
    send_if_due(email)


def audit_transfer(db: Session, transaction: Transaction, action: str) -> None:
    audit(db, action, db.get(User, transaction.user_id), ClientInfo())


def refuse_wrong_answer(
    transaction: Transaction,
    transfer: Transfer,
    answer: ProviderTransfer,
) -> None:
    """Is Paystack talking about the transfer we sent?"""
    expected = (transaction.amount, "NGN", transfer.recipient_code)
    if (answer.amount, answer.currency, answer.recipient_code) != expected:
        logger.error(
            "Transfer isn't what we sent: reference=%s", answer.reference
        )
        raise PaymentProviderError("Transfer doesn't match ours")


def apply_transfer_status(db: Session, answer: ProviderTransfer) -> None:
    """Do what Paystack's answer means. Safe to call many times."""
    transaction, transfer = lock_transfer(db, answer.reference)
    refuse_wrong_answer(transaction, transfer, answer)

    ours, theirs = transaction.status, answer.status

    if ours in UNFINISHED and theirs == "success":
        finish(db, transaction, transfer, "success", fee=answer.fee)

    elif ours in UNFINISHED and theirs in NOT_PAID:
        finish(db, transaction, transfer, "failed", "not_paid_by_bank")

    elif ours == "success" and theirs == "reversed":
        finish(db, transaction, transfer, "reversed", "sent_back_by_bank")

    elif ours in UNFINISHED:
        if theirs == "otp":
            logger.error(
                "Paystack wants a code typed in for every transfer."
                " Turn that off: reference=%s",
                answer.reference,
            )
        elif theirs not in ON_ITS_WAY:
            logger.warning(
                "Unknown transfer status: reference=%s", answer.reference
            )
        transfer.transfer_code = answer.transfer_code
        db.commit()

    elif (ours == "success") != (theirs == "success"):
        # For example: we gave the money back, and then it was paid.
        logger.error(
            "Transfer finished differently at Paystack:"
            " reference=%s ours=%s",
            answer.reference,
            ours,
        )
        audit_transfer(db, transaction, "transfer_mismatch")
        db.commit()

    else:
        # We already know. Committing nothing still frees the lock.
        db.commit()


def check_transfer(db: Session, reference: str) -> None:
    """A webhook mentioned this transfer. Ask Paystack what happened."""
    known = db.scalar(
        select(Transaction.id).where(
            Transaction.reference == reference,
            Transaction.type == "beneficiary_transfer",
        )
    )
    # Never keep a database transaction open while waiting for Paystack.
    db.commit()

    answer = get_payment_provider().get_transfer(reference) if known else None

    if answer is None:
        logger.warning("Webhook for an unknown transfer.")
        return

    apply_transfer_status(db, answer)


# ---------------------------------------------------------
# SEND
# ---------------------------------------------------------

def reserve_next(db: Session) -> str | None:
    """Take the next transfer that's due. Returns its reference.

    No lock is held afterwards, because the next step waits for Paystack.
    The new next_attempt_at keeps other workers away instead.
    """
    now = datetime.now(UTC)
    row = db.execute(
        select(Transfer, Transaction.reference)
        .join(Transaction, Transaction.id == Transfer.transaction_id)
        .where(Transfer.next_attempt_at <= now)
        .order_by(Transfer.next_attempt_at)
        .limit(1)
        .with_for_update(of=Transfer, skip_locked=True)
    ).first()

    if row is None:
        return None

    transfer, reference = row
    transfer.next_attempt_at = now + RESERVED_FOR
    db.commit()
    return reference


def choose_recipient(db: Session, transaction_id: UUID) -> bool:
    """Decide which bank account gets this money, for good.

    False means the user edited the account while we were registering it
    with Paystack. Nothing is saved, so the next try uses the new one.
    """
    transfer = db.scalars(
        select(Transfer).where(Transfer.transaction_id == transaction_id)
    ).one()

    if transfer.recipient_code is not None:
        db.commit()
        return True

    beneficiary = db.get(
        Beneficiary, transfer.beneficiary_id, populate_existing=True
    )
    account = (beneficiary.bank_code, beneficiary.account_number)
    code = beneficiary.provider_recipient_code

    if code is None:
        name = beneficiary.account_name
        db.commit()
        code = get_payment_provider().create_recipient(
            name=name,
            account_number=account[1],
            bank_code=account[0],
        )

    beneficiary = db.get(
        Beneficiary,
        transfer.beneficiary_id,
        with_for_update=True,
        populate_existing=True,
    )
    if (beneficiary.bank_code, beneficiary.account_number) != account:
        db.commit()
        return False

    beneficiary.provider_recipient_code = code
    # A worker that got stuck and came back must not change it.
    db.refresh(transfer)
    if transfer.recipient_code is None:
        transfer.recipient_code = code
        transfer.account_name = beneficiary.account_name
        transfer.bank_name = beneficiary.bank_name
        transfer.account_last4 = beneficiary.account_number[-4:]
    db.commit()
    return True


def start_attempt(db: Session, reference: str) -> Transfer | None:
    """Write down that we're about to send. None if it's finished.

    This is saved before the call. If the server stops halfway, we know
    it may have been sent.
    """
    transaction, transfer = lock_transfer(db, reference)

    if transaction.status not in UNFINISHED:
        db.commit()
        return None

    transfer.attempts += 1
    transfer.last_sent_at = datetime.now(UTC)
    db.commit()
    return transfer


def fail(db: Session, reference: str, reason: str) -> None:
    """Give the money back. Only when it surely wasn't sent."""
    transaction, transfer = lock_transfer(db, reference)
    if transaction.status in UNFINISHED:
        finish(db, transaction, transfer, "failed", reason)
    else:
        db.commit()


def forget_recipient(db: Session, transfer: Transfer) -> None:
    """Paystack refused this code. Register the account again next time.

    Otherwise every later payment to this person would fail too.
    """
    db.execute(
        update(Beneficiary)
        .where(
            Beneficiary.id == transfer.beneficiary_id,
            Beneficiary.provider_recipient_code == transfer.recipient_code,
        )
        .values(provider_recipient_code=None)
    )
    db.commit()


def is_too_old(transaction: Transaction, transfer: Transfer) -> bool:
    now = datetime.now(UTC)
    return now - transaction.created_at >= GIVE_UP_AFTER and (
        transfer.last_sent_at is None
        or now - transfer.last_sent_at >= SURELY_VISIBLE_AFTER
    )


def ask_about(db: Session, reference: str) -> str:
    """We may have sent this before. Returns known, unsent or too_old."""
    answer = get_payment_provider().get_transfer(reference)

    if answer is not None:
        apply_transfer_status(db, answer)
        return "known"

    transaction, transfer = lock_transfer(db, reference)
    too_old = is_too_old(transaction, transfer)
    accepted = transfer.transfer_code is not None
    db.commit()

    if accepted:
        # Paystack took it, and now says it never saw it. Sending again
        # or giving the money back could both be wrong.
        logger.error("Paystack lost a transfer: reference=%s", reference)
        raise PaymentProviderError("Accepted, then not found")

    return "too_old" if too_old else "unsent"


def send(db: Session, reference: str) -> None:
    """One try. Raises PaymentProviderError if we can't be sure."""
    provider = get_payment_provider()

    transaction, transfer = lock_transfer(db, reference)
    db.commit()

    if transfer.attempts > 0:
        found = ask_about(db, reference)
        if found == "known":
            return
        if found == "too_old":
            fail(db, reference, "never_sent")
            return

    try:
        if not choose_recipient(db, transaction.id):
            raise PaymentProviderError("Account edited meanwhile")
    except PaymentRejected:
        # Nothing has been sent yet, so this is certain.
        fail(db, reference, "account_refused")
        return

    transfer = start_attempt(db, reference)
    if transfer is None:
        return

    beneficiary = db.get(Beneficiary, transfer.beneficiary_id)
    reason = beneficiary.narration or "PaySplit transfer"
    db.commit()

    try:
        transfer_code = provider.send_transfer(
            amount=transaction.amount,
            recipient_code=transfer.recipient_code,
            reference=reference,
            reason=reason,
        )
    except PaymentRejected:
        found = ask_about(db, reference)
        if found == "known":
            return
        if transfer.attempts > 1:
            # An earlier try was unclear, and "refused" may mean "you've
            # already sent this". Keep asking.
            raise PaymentProviderError("Refused on a later try") from None
        forget_recipient(db, transfer)
        fail(db, reference, "account_refused")
        return

    _, transfer = lock_transfer(db, reference)
    transfer.transfer_code = transfer_code
    db.commit()

    # Sending only means "received". This says whether it was paid, and
    # what it cost.
    answer = provider.get_transfer(reference)
    if answer is not None:
        apply_transfer_status(db, answer)


def look_again_later(db: Session, reference: str) -> None:
    """It went well, but the bank hasn't answered yet."""
    transaction, transfer = lock_transfer(db, reference)
    if transaction.status in UNFINISHED:
        transfer.next_attempt_at = datetime.now(UTC) + ASK_AGAIN_AFTER
    db.commit()


def retry_later(db: Session, reference: str, error: Exception) -> None:
    """We couldn't find out. Never means it failed."""
    transaction, transfer = lock_transfer(db, reference)

    if transaction.status not in UNFINISHED:
        # A webhook finished it while we were waiting.
        db.commit()
        return

    if transfer.attempts == 0 and is_too_old(transaction, transfer):
        # We never even asked Paystack to send it.
        finish(db, transaction, transfer, "failed", "never_sent")
        return

    wait = RETRY_AFTER[min(transfer.failures, len(RETRY_AFTER) - 1)]
    transfer.failures += 1
    transfer.last_error = str(error)[:200]
    transfer.next_attempt_at = datetime.now(UTC) + wait
    transaction.status = "retrying"
    transfer_delayed(db, db.get(User, transaction.user_id), transaction)
    db.commit()

    logger.error(
        "Transfer is unclear: reference=%s failures=%s error=%s",
        reference,
        transfer.failures,
        transfer.last_error,
    )


def send_due_transfers(new_session: sessionmaker) -> None:
    """The worker's job. The only place money leaves from."""
    for _ in range(MAX_PER_RUN):
        with new_session() as db:
            reference = reserve_next(db)
            if reference is None:
                return

            try:
                send(db, reference)
            except PaymentProviderError as exc:
                db.rollback()
                retry_later(db, reference, exc)
                # Paystack may be down. Don't make every transfer wait
                # for its own timeout. The next run takes the next one.
                return

            look_again_later(db, reference)
