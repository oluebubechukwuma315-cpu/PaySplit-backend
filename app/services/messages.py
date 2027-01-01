"""The words we use, one function for each event.

Each saves the message and returns the email to send after the commit,
if there is one. Never put a full account number, BVN or code in here.
"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.text import format_moment, format_naira
from app.integrations.email.base import EmailMessage
from app.models.kyc_verification import KycVerification
from app.models.split import SplitAllocation, SplitExecution
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.models.user import User
from app.services.notifications import notify

SPLIT_TITLES = {
    "successful": "Your salary was split",
    "partially_completed": "Part of your salary was split",
    "failed": "Your salary wasn't split",
}

SKIP_REASONS = {
    "amount_too_small": "the amount was too small",
    "insufficient_funds": "not enough money",
    "single_limit_exceeded": "over the limit for one transfer",
    "daily_limit_exceeded": "over the daily limit",
}


def reference_line(transaction: Transaction) -> str:
    return f"Reference: {transaction.reference}"


def date_line(transaction: Transaction) -> str:
    return f"Date: {format_moment(transaction.completed_at)}"


def salary_received(
    db: Session,
    user: User,
    transaction: Transaction,
) -> EmailMessage | None:
    amount = format_naira(transaction.amount)
    source = transaction.source_name or "your employer"

    return notify(
        db,
        user,
        "salary_received",
        transaction.id,
        title="Your salary arrived",
        body=f"{amount} from {source} is in your salary account.",
        link=("transaction", transaction.id),
        details=[reference_line(transaction), date_line(transaction)],
    )


def describe_problem(allocation: SplitAllocation) -> str:
    name = allocation.destination_name
    if allocation.status == "skipped":
        why = SKIP_REASONS.get(allocation.reason, "something was wrong")
        return f"{name} was skipped: {why}."
    return f"{name} wasn't paid."


def split_finished(
    db: Session,
    user: User,
    execution: SplitExecution,
    allocations: list[SplitAllocation],
) -> EmailMessage | None:
    problems = [
        describe_problem(allocation)
        for allocation in sorted(allocations, key=lambda a: a.priority)
        if allocation.status != "success"
    ]
    total = len(allocations)
    done = f"{total - len(problems)} of {total}"
    noun = "rule" if total == 1 else "rules"

    return notify(
        db,
        user,
        "split_completed",
        execution.id,
        title=SPLIT_TITLES[execution.status],
        body=" ".join([f"{done} {noun} done.", *problems]),
        link=("split", execution.id),
    )


def transfer_paid(
    db: Session,
    user: User,
    transaction: Transaction,
    transfer: Transfer,
) -> EmailMessage | None:
    amount = format_naira(transaction.amount)
    # The account that was really paid. Empty for old transfers.
    account = []
    if transfer.account_last4:
        hidden = f"******{transfer.account_last4}"
        account = [
            f"Account: {transfer.account_name}, {transfer.bank_name}, {hidden}"
        ]

    return notify(
        db,
        user,
        "transfer_receipt",
        transaction.id,
        title="Your transfer arrived",
        body=f"{amount} was paid to {transaction.destination_name}.",
        link=("transaction", transaction.id),
        details=[
            *account,
            reference_line(transaction),
            date_line(transaction),
        ],
    )


def transfer_not_paid(
    db: Session,
    user: User,
    transaction: Transaction,
) -> EmailMessage | None:
    amount = format_naira(transaction.amount)
    name = transaction.destination_name
    back = "The money is back in your salary account."

    if transaction.status == "reversed":
        title = "The bank sent a transfer back"
        body = f"{name}'s bank returned {amount}. {back}"
    else:
        title = "A transfer didn't go through"
        body = f"{amount} to {name} wasn't paid. {back}"
        if transaction.failure_reason == "account_refused":
            body += " Please check their account details."

    return notify(
        db,
        user,
        "transfer_failed",
        transaction.id,
        title=title,
        body=body,
        link=("transaction", transaction.id),
        details=[reference_line(transaction)],
    )


def transfer_delayed(
    db: Session,
    user: User,
    transaction: Transaction,
) -> EmailMessage | None:
    amount = format_naira(transaction.amount)

    return notify(
        db,
        user,
        "transfer_delayed",
        transaction.id,
        title="A transfer is taking longer",
        body=(
            f"{amount} to {transaction.destination_name} is taking longer"
            " than usual. We're still working on it, so you don't need to"
            " do anything."
        ),
        link=("transaction", transaction.id),
    )


def identity_decided(
    db: Session,
    user: User,
    verification: KycVerification,
    approved: bool,
) -> None:
    """Only in the app. KYC sends its own emails."""
    notify(
        db,
        user,
        "verification_result",
        # Each try has its own reference, and one decision.
        verification.reference or verification.id,
        title=(
            "Your identity is verified"
            if approved
            else "We couldn't verify your identity"
        ),
        body=(
            "You can now finish setting up your account."
            if approved
            else "Please contact PaySplit support."
        ),
    )


def password_changed(db: Session, user: User) -> None:
    """Only in the app. The password functions send their own email."""
    notify(
        db,
        user,
        "security_alert",
        # Every change is a new event.
        uuid4(),
        title="Your password was changed",
        body=(
            f"This was on {format_moment(datetime.now(UTC))}. If it wasn't"
            " you, reset your password now."
        ),
    )
