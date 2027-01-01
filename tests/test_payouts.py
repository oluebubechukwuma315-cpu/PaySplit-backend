"""Payouts: money leaves once, or comes back. Never both, never twice."""

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

import app.services.collection_account as collection_account_service
import app.services.salary as salary_service
from app.core.clock import lagos_today
from app.core.config import settings
from app.integrations.payments.base import PaymentProviderError
from app.integrations.payments.fake import (
    FAILING_ACCOUNT,
    TRANSFER_FEE,
    FakePaymentProvider,
)
from app.models.audit_event import AuditEvent
from app.models.destination import Beneficiary
from app.models.job_run import JobRun
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerJournal
from app.models.split import SplitAllocation, SplitExecution
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.services import payouts, reconciliation
from app.services import splits as split_service
from app.services.ledger import check_ledger, get_user_balances
from tests.conftest import TestingSessionLocal
from tests.helpers import (
    API_KEY,
    WEBHOOK_URL,
    add_beneficiary,
    add_rule,
    add_wallet,
    at_the_same_moment,
    create_user,
    login,
    old_header,
    pay,
    webhook_body,
)

SALARY = 1_000_000
SHARE = 300_000


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@pytest.fixture(autouse=True)
def provider(monkeypatch):
    fake = FakePaymentProvider()
    for module in (
        collection_account_service,
        salary_service,
        payouts,
        reconciliation,
    ):
        monkeypatch.setattr(module, "get_payment_provider", lambda: fake)

    monkeypatch.setattr(settings, "paystack_secret_key", API_KEY)
    monkeypatch.setattr(settings, "paystack_webhook_secret", "")
    monkeypatch.setattr(settings, "tier1_single_transfer_limit", 10**12)
    monkeypatch.setattr(settings, "tier1_daily_outgoing_limit", 10**12)
    return fake


@pytest.fixture(autouse=True)
def only_this_tests_transfers(db):
    """Other tests leave transfers behind. Don't send those here."""
    db.execute(update(Transfer).values(next_attempt_at=None))
    db.commit()


@pytest.fixture(autouse=True)
def ledger_stays_healthy(db):
    yield
    db.rollback()
    assert check_ledger(db) == []


@pytest.fixture
def user(db):
    return create_user(db)


@pytest.fixture
def mum(db, user):
    return add_beneficiary(db, user)


def split(db, provider, user):
    payin = salary_service.record_salary(
        db, pay(db, provider, user, SALARY)
    )
    execution, _ = split_service.run_split(db, payin.id, "auto")
    return execution


@pytest.fixture
def transaction(db, provider, user, mum):
    """₦3,000 of a ₦10,000 salary, set aside for Mum."""
    add_rule(db, user, mum, amount=SHARE)
    split(db, provider, user)
    return db.scalar(
        select(Transaction).where(Transaction.beneficiary_id == mum.id)
    )


def run_worker():
    payouts.send_due_transfers(TestingSessionLocal)


def make_due(db, transaction, **changes):
    """Skip the wait. Changes are written to the transfer."""
    db.execute(
        update(Transfer)
        .where(Transfer.transaction_id == transaction.id)
        .values(next_attempt_at=datetime.now(UTC), **changes)
    )
    db.commit()


def transfer_of(db, transaction):
    db.rollback()
    return db.scalars(
        select(Transfer)
        .where(Transfer.transaction_id == transaction.id)
        .execution_options(populate_existing=True)
    ).one()


def status_of(db, transaction):
    db.rollback()
    db.refresh(transaction)
    return transaction.status


def balances(db, user):
    db.rollback()
    found = get_user_balances(db, user)
    return found.salary, found.in_transit


def journals(db, transaction):
    return db.scalars(
        select(LedgerJournal.kind)
        .where(LedgerJournal.transaction_id == transaction.id)
        .order_by(LedgerJournal.created_at)
    ).all()


def allocation_of(db, transaction):
    db.rollback()
    return db.execute(
        select(SplitAllocation, SplitExecution)
        .join(SplitExecution)
        .where(SplitAllocation.transaction_id == transaction.id)
        .execution_options(populate_existing=True)
    ).one()


def audits(db, user, action):
    return db.scalar(
        select(func.count(AuditEvent.id)).where(
            AuditEvent.user_id == user.id, AuditEvent.action == action
        )
    )


def webhook(client, reference, event="transfer.success"):
    body = webhook_body(reference, event)
    return client.post(WEBHOOK_URL, content=body, headers=old_header(body))


def set_status(provider, transaction, status):
    provider.transfers[transaction.reference].status = status


def assert_paid(db, user, transaction):
    assert status_of(db, transaction) == "success"
    assert balances(db, user) == (SALARY - SHARE, 0)
    assert journals(db, transaction) == ["post", "settle"]


def assert_given_back(db, user, transaction, reason):
    assert status_of(db, transaction) == "failed"
    assert transaction.failure_reason == reason
    assert balances(db, user) == (SALARY, 0)
    assert journals(db, transaction) == ["post", "return"]


def assert_waiting(db, user, transaction, status="retrying"):
    assert status_of(db, transaction) == status
    assert balances(db, user) == (SALARY - SHARE, SHARE)
    assert journals(db, transaction) == ["post"]
    assert transfer_of(db, transaction).next_attempt_at is not None


# --------------------------------------------------
# WHEN IT WORKS
# --------------------------------------------------

def test_mum_is_paid(db, user, mum, provider, transaction):
    assert_waiting(db, user, transaction, "pending")

    run_worker()

    assert_paid(db, user, transaction)
    sent = provider.transfers[transaction.reference]
    assert sent.amount == SHARE
    assert sent.recipient_code.endswith(mum.account_number)

    allocation, execution = allocation_of(db, transaction)
    assert (allocation.status, allocation.actual_amount) == ("success", SHARE)
    assert execution.status == "successful"
    assert execution.completed_at is not None

    transfer = transfer_of(db, transaction)
    assert transfer.next_attempt_at is None
    assert (transfer.attempts, transfer.failures) == (1, 0)
    assert transfer.transfer_code == sent.transfer_code
    assert audits(db, user, "transfer_succeeded") == 1

    # Nothing is left to do.
    provider.calls.clear()
    run_worker()
    assert provider.calls == []


def test_paysplit_pays_the_fee(db, user, provider, transaction):
    run_worker()

    # What Paystack holds is what we wrote down.
    settled = db.scalars(
        select(LedgerJournal).where(
            LedgerJournal.transaction_id == transaction.id,
            LedgerJournal.kind == "settle",
        )
    ).one()
    lines = db.execute(
        select(LedgerAccount.kind, LedgerEntry.direction, LedgerEntry.amount)
        .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
        .where(LedgerEntry.journal_id == settled.id)
    ).all()
    assert sorted(map(tuple, lines)) == [
        ("payouts_in_transit", "debit", SHARE),
        ("provider_balance", "credit", TRANSFER_FEE),
        ("provider_balance", "credit", SHARE),
        ("provider_fees", "debit", TRANSFER_FEE),
    ]


def test_the_recipient_is_reused(db, user, mum, provider, transaction):
    run_worker()
    split(db, provider, user)
    run_worker()

    assert provider.calls.count("create_recipient") == 1
    assert len(provider.transfers) == 2


def test_the_bank_takes_its_time(client, db, user, provider, transaction):
    provider.transfer_status = "pending"
    run_worker()
    assert_waiting(db, user, transaction, "pending")

    set_status(provider, transaction, "success")
    for _ in range(10):
        assert webhook(client, transaction.reference).status_code == 200

    assert_paid(db, user, transaction)
    assert audits(db, user, "transfer_succeeded") == 1


def test_a_lost_webhook(db, user, provider, transaction):
    """The worker asks again by itself, and doesn't send again."""
    provider.transfer_status = "pending"
    run_worker()
    set_status(provider, transaction, "success")
    make_due(db, transaction)
    run_worker()

    assert_paid(db, user, transaction)
    assert provider.calls.count("send_transfer") == 1


# --------------------------------------------------
# NEVER TWICE
# --------------------------------------------------

def test_timeout_after_paystack_got_it(db, user, provider, transaction):
    provider.lost_answers = {"send_transfer"}
    run_worker()
    assert_waiting(db, user, transaction)

    provider.lost_answers = set()
    make_due(db, transaction)
    run_worker()

    assert_paid(db, user, transaction)
    assert provider.calls.count("send_transfer") == 1


def test_timeout_before_paystack_got_it(db, user, provider, transaction):
    provider.unreachable = {"send_transfer"}
    run_worker()
    assert_waiting(db, user, transaction)

    provider.unreachable = set()
    make_due(db, transaction)
    run_worker()

    assert_paid(db, user, transaction)
    # Sent again, but with the same reference.
    assert list(provider.transfers) == [transaction.reference]


@pytest.mark.parametrize("arrived", [True, False])
def test_the_server_dies_while_sending(
    db, user, provider, transaction, monkeypatch, arrived
):
    class Died(BaseException):
        pass

    real = provider.send_transfer

    def die(**kwargs):
        if arrived:
            real(**kwargs)
        raise Died

    monkeypatch.setattr(provider, "send_transfer", die)
    with pytest.raises(Died):
        run_worker()
    monkeypatch.setattr(provider, "send_transfer", real)

    assert transfer_of(db, transaction).attempts == 1
    assert_waiting(db, user, transaction, "pending")

    # Nobody touches it until the reservation ends.
    provider.calls.clear()
    run_worker()
    assert provider.calls == []

    make_due(db, transaction)
    run_worker()

    assert provider.calls[0] == "get_transfer"
    assert_paid(db, user, transaction)
    assert len(provider.transfers) == 1


def test_two_workers_at_once(db, user, provider):
    for number in range(6):
        add_rule(
            db, user, add_beneficiary(db, user, f"B{number}"), amount=1_000
        )
    split(db, provider, user)

    at_the_same_moment(*[lambda _: run_worker() for _ in range(3)])

    assert provider.calls.count("send_transfer") == 6
    assert len(provider.transfers) == 6
    assert balances(db, user) == (SALARY - 6_000, 0)


def test_no_lock_is_held_while_waiting_for_paystack(
    db, user, provider, transaction, monkeypatch
):
    """A webhook can finish the transfer in the middle of sending."""
    real = provider.send_transfer

    def send_and_hear_back(**kwargs):
        code = real(**kwargs)
        with TestingSessionLocal() as other:
            payouts.check_transfer(other, kwargs["reference"])
        raise PaymentProviderError(f"timed out {code}")

    monkeypatch.setattr(provider, "send_transfer", send_and_hear_back)
    run_worker()

    # The timeout comes last, and must not undo "success".
    assert_paid(db, user, transaction)
    assert transfer_of(db, transaction).next_attempt_at is None


def test_accepted_and_then_lost(db, user, provider, transaction, caplog):
    provider.transfer_status = "pending"
    run_worker()
    provider.transfers.clear()

    transaction.created_at -= timedelta(days=3)
    db.commit()
    make_due(
        db,
        transaction,
        last_sent_at=datetime.now(UTC) - timedelta(days=3),
    )
    run_worker()

    # A person must look. We neither send again nor give money back.
    assert_waiting(db, user, transaction)
    assert provider.calls.count("send_transfer") == 1
    assert "Paystack lost a transfer" in caplog.text


# --------------------------------------------------
# WHEN IT FAILS
# --------------------------------------------------

def test_the_bank_refuses(db, user, provider, mum):
    mum.account_number = FAILING_ACCOUNT
    db.commit()
    add_rule(db, user, mum, amount=SHARE)
    split(db, provider, user)
    sent = db.scalar(
        select(Transaction).where(Transaction.beneficiary_id == mum.id)
    )
    run_worker()

    assert_given_back(db, user, sent, "not_paid_by_bank")
    allocation, execution = allocation_of(db, sent)
    assert (allocation.status, allocation.actual_amount) == ("failed", 0)
    assert allocation.reason == "not_paid_by_bank"
    assert execution.status == "failed"
    assert audits(db, user, "transfer_failed") == 1


@pytest.mark.parametrize(
    "status", ["failed", "rejected", "blocked", "abandoned", "reversed"]
)
def test_every_way_of_not_being_paid(
    client, db, user, provider, transaction, status
):
    provider.transfer_status = "pending"
    run_worker()
    set_status(provider, transaction, status)
    webhook(client, transaction.reference, "transfer.failed")

    assert_given_back(db, user, transaction, "not_paid_by_bank")


def test_paystack_refuses_the_account(db, user, provider, transaction):
    provider.rejects = True
    run_worker()

    assert_given_back(db, user, transaction, "account_refused")
    assert provider.transfers == {}


def test_refused_on_the_first_try(db, user, provider, transaction, mum):
    mum.provider_recipient_code = "RCP_unknown"
    db.commit()
    run_worker()

    assert_given_back(db, user, transaction, "account_refused")
    # We asked before giving the money back.
    assert provider.calls[-1] == "get_transfer"


def test_a_refused_code_does_not_stick(db, user, provider, transaction, mum):
    """Paystack forgot this recipient. Mum must be paid next time."""
    mum.provider_recipient_code = "RCP_deleted"
    db.commit()
    run_worker()
    assert_given_back(db, user, transaction, "account_refused")

    split(db, provider, user)
    run_worker()
    assert balances(db, user) == (2 * SALARY - SHARE, 0)
    assert len(provider.transfers) == 1


def test_a_restart_keeps_the_recipients(
    db, user, provider, transaction, monkeypatch
):
    run_worker()
    split(db, provider, user)

    restarted = FakePaymentProvider()
    monkeypatch.setattr(payouts, "get_payment_provider", lambda: restarted)
    run_worker()

    assert restarted.calls.count("create_recipient") == 0
    assert balances(db, user) == (2 * SALARY - 2 * SHARE, 0)


def test_refused_after_an_unclear_try(db, user, provider, transaction):
    """It may mean "you've already sent this"."""
    provider.unreachable = {"send_transfer"}
    run_worker()
    provider.unreachable = set()
    provider.rejects = True
    make_due(db, transaction)
    run_worker()

    assert_waiting(db, user, transaction)


def test_some_paid_some_not(db, user, provider):
    failing = add_beneficiary(db, user, "Closed account")
    failing.account_number = FAILING_ACCOUNT
    db.commit()
    for to in (add_beneficiary(db, user), failing, add_wallet(db, user)):
        add_rule(db, user, to, amount=1_000)
    execution = split(db, provider, user)
    run_worker()

    db.rollback()
    db.refresh(execution)
    assert execution.status == "partially_completed"
    # The wallet and Mum. The failed one is back in salary.
    assert balances(db, user) == (SALARY - 2_000, 0)


def test_two_transfers_of_one_split_finish_together(
    db, user, provider, monkeypatch
):
    """Without a lock, each sees the other as pending forever."""
    provider.transfer_status = "pending"
    for name in ("Mum", "Tunde"):
        add_rule(db, user, add_beneficiary(db, user, name), amount=1_000)
    execution = split(db, provider, user)
    run_worker()

    for transfer in provider.transfers.values():
        transfer.status = "success"

    meet = threading.Barrier(2)
    real = payouts.execution_status

    def count_then_wait(statuses):
        status = real(statuses)
        try:
            meet.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return status

    monkeypatch.setattr(payouts, "execution_status", count_then_wait)
    at_the_same_moment(
        *[
            lambda session, r=reference: payouts.check_transfer(session, r)
            for reference in provider.transfers
        ]
    )

    db.rollback()
    db.refresh(execution)
    assert execution.status == "successful"


def test_paid_and_failed_at_the_same_moment(
    db, user, provider, transaction, monkeypatch
):
    """Only one of them may move the money."""
    provider.transfer_status = "pending"
    run_worker()
    paid = provider.transfers[transaction.reference]
    paid.status = "success"
    failed = replace(paid, status="failed")

    # Hold each one after it has read the transaction.
    meet = threading.Barrier(2)

    def wait_for_the_other(*args):
        try:
            meet.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass

    monkeypatch.setattr(payouts, "refuse_wrong_answer", wait_for_the_other)
    at_the_same_moment(
        *[
            lambda session, a=answer: payouts.apply_transfer_status(session, a)
            for answer in (paid, failed)
        ]
    )

    assert len(journals(db, transaction)) == 2
    assert audits(db, user, "transfer_mismatch") == 1


# --------------------------------------------------
# WHEN WE DON'T KNOW
# --------------------------------------------------

def test_the_waits_get_longer(db, user, provider, transaction):
    provider.down = True
    waits = []
    for _ in range(6):
        make_due(db, transaction)
        run_worker()
        left = transfer_of(db, transaction).next_attempt_at - datetime.now(UTC)
        waits.append(round(left.total_seconds() / 60))

    assert waits == [1, 5, 15, 60, 60, 60]
    assert_waiting(db, user, transaction)


def test_paystack_is_down_for_days(db, user, provider, transaction):
    """We may have sent it. Time passing proves nothing."""
    provider.lost_answers = {"send_transfer"}
    run_worker()
    provider.down = True
    transaction.created_at -= timedelta(days=3)
    db.commit()
    make_due(
        db, transaction, last_sent_at=datetime.now(UTC) - timedelta(days=3)
    )
    run_worker()
    assert_waiting(db, user, transaction)

    provider.down = False
    make_due(db, transaction)
    run_worker()
    assert_paid(db, user, transaction)


@pytest.mark.parametrize(
    ("created_hours_ago", "sent_minutes_ago", "gives_up"),
    [
        (23, 120, False),
        # Sent moments ago. It may not show up yet.
        (25, 10, False),
        (25, 61, True),
    ],
)
def test_giving_up_needs_time_and_a_clear_answer(
    db, user, provider, transaction, created_hours_ago, sent_minutes_ago,
    gives_up,
):
    provider.unreachable = {"send_transfer"}
    run_worker()

    now = datetime.now(UTC)
    transaction.created_at = now - timedelta(hours=created_hours_ago)
    db.commit()
    make_due(
        db,
        transaction,
        last_sent_at=now - timedelta(minutes=sent_minutes_ago),
    )
    run_worker()

    if gives_up:
        assert_given_back(db, user, transaction, "never_sent")
    else:
        assert_waiting(db, user, transaction)


def test_never_even_tried_for_a_day(db, user, provider, transaction):
    provider.down = True
    run_worker()
    assert_waiting(db, user, transaction)

    transaction.created_at -= timedelta(days=1)
    db.commit()
    make_due(db, transaction)
    run_worker()

    assert_given_back(db, user, transaction, "never_sent")


def test_one_timeout_ends_the_run(db, user, provider):
    for name in ("Mum", "Tunde"):
        add_rule(db, user, add_beneficiary(db, user, name), amount=1_000)
    split(db, provider, user)
    provider.down = True

    run_worker()
    assert provider.calls.count("create_recipient") == 1

    # The first one waits its turn, so the other isn't stuck behind it.
    provider.down = False
    run_worker()
    assert len(provider.transfers) == 1


@pytest.mark.parametrize(
    "change", [{"amount": 1}, {"currency": "USD"}, {"recipient_code": "RCP_x"}]
)
def test_an_answer_about_something_else(
    db, user, provider, transaction, change
):
    provider.transfer_status = "pending"
    run_worker()
    for field, value in {"status": "success", **change}.items():
        setattr(provider.transfers[transaction.reference], field, value)
    make_due(db, transaction)
    run_worker()

    assert_waiting(db, user, transaction)


@pytest.mark.parametrize(
    ("status", "logged"), [("otp", "code typed in"), ("new_word", "Unknown")]
)
def test_statuses_that_need_a_person(
    db, user, provider, transaction, caplog, status, logged
):
    provider.transfer_status = status
    run_worker()

    assert_waiting(db, user, transaction, "pending")
    assert logged in caplog.text


# --------------------------------------------------
# AFTER IT'S FINISHED
# --------------------------------------------------

def test_the_bank_sends_it_back(client, db, user, provider, transaction):
    run_worker()
    set_status(provider, transaction, "reversed")
    for _ in range(3):
        webhook(client, transaction.reference, "transfer.reversed")

    assert status_of(db, transaction) == "reversed"
    assert balances(db, user) == (SALARY, 0)
    assert journals(db, transaction) == ["post", "settle", "reverse"]
    allocation, execution = allocation_of(db, transaction)
    assert (allocation.status, allocation.actual_amount) == ("failed", 0)
    assert execution.status == "failed"
    assert audits(db, user, "transfer_reversed") == 1


def test_a_late_failed_webhook_changes_nothing(
    client, db, user, provider, transaction
):
    run_worker()
    webhook(client, transaction.reference, "transfer.failed")

    assert_paid(db, user, transaction)
    assert audits(db, user, "transfer_mismatch") == 0


def test_paid_after_we_gave_the_money_back(
    client, db, user, provider, transaction, caplog
):
    provider.transfer_status = "failed"
    run_worker()
    set_status(provider, transaction, "success")
    webhook(client, transaction.reference)

    assert_given_back(db, user, transaction, "not_paid_by_bank")
    assert audits(db, user, "transfer_mismatch") == 1
    assert "finished differently" in caplog.text


# --------------------------------------------------
# THE WEBHOOK
# --------------------------------------------------

def test_paystack_is_believed_not_the_webhook(
    client, db, user, provider, transaction
):
    provider.transfer_status = "pending"
    run_worker()
    assert webhook(client, transaction.reference).status_code == 200

    assert_waiting(db, user, transaction, "pending")


def test_webhooks_we_cannot_use(client, db, user, provider, transaction):
    assert webhook(client, "pay-unknown").status_code == 200
    # Our own reference, but nothing was sent yet.
    assert webhook(client, transaction.reference).status_code == 200

    body = webhook_body(transaction.reference, "transfer.success")
    bad = client.post(
        WEBHOOK_URL, content=body, headers=old_header(body, "wrong")
    )
    assert bad.status_code == 401
    assert_waiting(db, user, transaction, "pending")


def test_a_salary_reference_is_not_a_transfer(client, db, user, provider):
    payin = salary_service.record_salary(db, pay(db, provider, user, SALARY))

    assert webhook(client, payin.reference).status_code == 200
    assert "get_transfer" not in provider.calls


def test_paystack_down_during_a_webhook(
    client, db, user, provider, transaction
):
    provider.transfer_status = "pending"
    run_worker()
    provider.down = True

    # Not a 200, so Paystack tells us again later.
    assert webhook(client, transaction.reference).status_code == 503


# --------------------------------------------------
# THE BENEFICIARY CHANGES
# --------------------------------------------------

def test_an_edit_during_a_retry(db, user, provider, transaction, mum):
    old = mum.account_number
    provider.unreachable = {"send_transfer"}
    run_worker()

    db.rollback()
    db.refresh(mum)
    mum.account_number = "2222222222"
    mum.provider_recipient_code = None
    db.commit()

    provider.unreachable = set()
    make_due(db, transaction)
    run_worker()

    sent = provider.transfers[transaction.reference]
    assert sent.recipient_code.endswith(old)


def test_an_edit_while_we_register_the_account(
    db, user, provider, transaction, mum, monkeypatch
):
    real = provider.create_recipient

    def edit_meanwhile(**kwargs):
        code = real(**kwargs)
        with TestingSessionLocal() as other:
            row = other.get(Beneficiary, mum.id)
            row.account_number = "2222222222"
            row.provider_recipient_code = None
            other.commit()
        return code

    monkeypatch.setattr(provider, "create_recipient", edit_meanwhile)
    run_worker()

    # The old account's code must not end up on the new account.
    db.rollback()
    db.refresh(mum)
    assert mum.provider_recipient_code is None
    assert provider.transfers == {}

    monkeypatch.setattr(provider, "create_recipient", real)
    make_due(db, transaction)
    run_worker()
    sent = provider.transfers[transaction.reference]
    assert sent.recipient_code.endswith("2222222222")


def test_delete_works_again_once_it_is_paid(
    client, db, user, provider, transaction, mum
):
    headers = login(client, user)
    db.execute(
        update(SplitRule)
        .where(SplitRule.user_id == user.id)
        .values(deleted_at=datetime.now(UTC))
    )
    db.commit()
    url = f"/api/v1/beneficiaries/{mum.id}"

    assert client.delete(url, headers=headers).status_code == 409
    run_worker()
    assert client.delete(url, headers=headers).status_code == 204


# --------------------------------------------------
# THE DAILY CHECK
# --------------------------------------------------

@pytest.fixture
def daily_check(db, monkeypatch):
    monkeypatch.setattr(settings, "payment_provider", "paystack")
    db.query(JobRun).delete()
    db.commit()
    return lambda: reconciliation.run_daily_check(TestingSessionLocal)


def test_a_missed_salary_is_found_and_split(
    db, user, provider, mum, daily_check
):
    add_rule(db, user, mum, amount=SHARE)
    reference = pay(db, provider, user, SALARY)

    daily_check()

    db.rollback()
    assert salary_service.find_salary(db, reference) is not None
    assert balances(db, user) == (SALARY - SHARE, SHARE)


def test_it_runs_once_a_day(db, provider, daily_check):
    daily_check()
    daily_check()
    assert provider.calls.count("get_balance") == 1

    run = db.get(JobRun, "daily_check")
    lagos = run.next_run_at + timedelta(hours=1)
    assert lagos.astimezone(UTC).hour == 1
    assert lagos.astimezone(UTC).date() == lagos_today() + timedelta(days=1)


def test_a_broken_run_is_tried_again(db, provider, daily_check):
    provider.down = True
    with pytest.raises(PaymentProviderError):
        daily_check()
    # Not every 10 seconds, though.
    provider.down = False
    provider.calls.clear()
    daily_check()
    assert provider.calls == []

    db.execute(update(JobRun).values(next_run_at=datetime.now(UTC)))
    db.commit()
    daily_check()
    assert "get_balance" in provider.calls


def test_it_looks_back_to_the_last_run_that_worked(
    db, provider, daily_check, monkeypatch
):
    last = datetime.now(UTC) - timedelta(days=4)
    db.add(JobRun(name="daily_check", next_run_at=last, last_success_at=last))
    db.commit()
    asked = []
    monkeypatch.setattr(
        provider, "list_salary_payments", lambda since: asked.append(since) or []
    )
    daily_check()

    assert asked == [last - timedelta(days=1)]


def test_the_fake_is_not_checked(provider):
    reconciliation.run_daily_check(TestingSessionLocal)
    assert provider.calls == []


@pytest.mark.parametrize(
    ("ours", "on_its_way", "theirs", "fine"),
    [
        (1_000, 0, 1_000, True),
        (1_000, 0, 999, False),
        (1_000, 0, 1_001, False),
        (1_000, 300, 700, True),
        (1_000, 300, 1_000, True),
        (1_000, 300, 699, False),
    ],
)
def test_the_balance_is_compared_and_never_fixed(
    db, provider, monkeypatch, caplog, ours, on_its_way, theirs, fine
):
    held = {"provider_balance": ours, "payouts_in_transit": on_its_way}
    monkeypatch.setattr(
        reconciliation, "get_balance", lambda _, account: held[account.kind]
    )
    monkeypatch.setattr(provider, "get_balance", lambda: theirs)
    before = db.scalar(select(func.count(LedgerJournal.id)))

    assert reconciliation.compare_balance(db) is fine

    assert ("balance is wrong" in caplog.text) is not fine
    assert db.scalar(select(func.count(LedgerJournal.id))) == before
