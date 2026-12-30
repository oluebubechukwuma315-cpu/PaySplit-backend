"""The split engine: what a salary does when it arrives."""

import random
import sys
import threading
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

import app.services.collection_account as collection_account_service
import app.services.salary as salary_service
from app import worker
from app.core.client import ClientInfo
from app.core.clock import lagos_midnight, lagos_today
from app.core.config import settings
from app.core.errors import AppError
from app.integrations.payments.fake import FakePaymentProvider
from app.models.audit_event import AuditEvent
from app.models.destination import Wallet
from app.models.kyc_verification import KycVerification
from app.models.salary import CollectionAccount
from app.models.split import SplitAllocation, SplitExecution
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.services import splits as split_service
from app.services import wallet as wallet_service
from app.services.ledger import check_ledger, get_user_balances
from app.services.split_plan import Limits, plan_split
from tests.conftest import TestingSessionLocal
from tests.helpers import (
    API_KEY,
    WEBHOOK_URL,
    add_beneficiary,
    add_wallet,
    create_user,
    login,
    old_header,
    webhook_body,
)

URL = "/api/v1/splits"
NAIRA = 100
PLENTY = 10**12


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@pytest.fixture(autouse=True)
def provider(monkeypatch):
    fake = FakePaymentProvider()
    for module in (collection_account_service, salary_service):
        monkeypatch.setattr(module, "get_payment_provider", lambda: fake)

    monkeypatch.setattr(settings, "paystack_secret_key", API_KEY)
    monkeypatch.setattr(settings, "paystack_webhook_secret", "")
    set_limits(monkeypatch)
    return fake


def set_limits(monkeypatch, single=PLENTY, daily=PLENTY):
    monkeypatch.setattr(settings, "tier1_single_transfer_limit", single)
    monkeypatch.setattr(settings, "tier1_daily_outgoing_limit", daily)


@pytest.fixture(autouse=True)
def ledger_stays_healthy(db):
    yield
    db.rollback()
    assert check_ledger(db) == []


@pytest.fixture
def user(db):
    return create_user(db)


@pytest.fixture
def headers(client, user):
    return login(client, user)


def add_rule(db, user, destination, *, bp=None, amount=None, **changes):
    is_wallet = isinstance(destination, Wallet)
    rule = SplitRule(
        user_id=user.id,
        name=destination.name,
        destination_type="wallet" if is_wallet else "beneficiary",
        wallet_id=destination.id if is_wallet else None,
        beneficiary_id=None if is_wallet else destination.id,
        method="fixed" if bp is None else "percentage",
        amount=amount,
        percentage_bp=bp,
        **{"priority": 10, "status": "active", **changes},
    )
    db.add(rule)
    db.commit()
    return rule


def pay(db, provider, user, amount):
    """Someone pays this user. Returns the provider's reference."""
    account = db.scalar(
        select(CollectionAccount).where(CollectionAccount.user_id == user.id)
    )
    if account is None:
        collection_account_service.create_collection_account(db, user)
        return pay(db, provider, user, amount)

    return provider.receive_payment(
        account.account_number, account.provider_customer_code, amount
    ).reference


def record(db, provider, user, amount=100_000 * NAIRA):
    """Salary is saved, but the server stops before the split."""
    return salary_service.record_salary(
        db, pay(db, provider, user, amount)
    )


def send_webhook(client, reference):
    body = webhook_body(reference)
    return client.post(WEBHOOK_URL, content=body, headers=old_header(body))


def run_worker(older_than=timedelta(0)):
    split_service.split_due_payins(TestingSessionLocal, older_than)


def executions(db, user):
    db.rollback()
    return db.scalars(
        select(SplitExecution)
        .where(SplitExecution.user_id == user.id)
        .order_by(SplitExecution.created_at)
    ).all()


def allocations(db, execution):
    return db.scalars(
        select(SplitAllocation)
        .where(SplitAllocation.execution_id == execution.id)
        .order_by(SplitAllocation.priority)
    ).all()


def balances(db, user):
    db.rollback()
    found = get_user_balances(db, user)
    return found.salary, found.wallets_total, found.in_transit


def is_due(db, payin):
    db.rollback()
    db.refresh(payin)
    return payin.auto_split_due


def error_code(response):
    return response.json()["error"]["code"]


def at_the_same_moment(*jobs):
    """Run each job in its own thread and session. Returns the results."""
    results = []

    def run(job):
        with TestingSessionLocal() as session:
            results.append(job(session))

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    return results


def slow_plan(monkeypatch):
    """Hold each split after it has planned.

    Without the lock, both would have the same picture by now.
    """
    meet = threading.Barrier(2)
    real = split_service.make_plan

    def plan_then_wait(*args, **kwargs):
        plan = real(*args, **kwargs)
        try:
            meet.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return plan

    monkeypatch.setattr(split_service, "make_plan", plan_then_wait)


# --------------------------------------------------
# THE ARITHMETIC
# --------------------------------------------------

def fake_rule(priority=10, bp=None, amount=None, to="wallet"):
    return SimpleNamespace(
        id=uuid4(),
        created_at=priority,
        priority=priority,
        destination_type=to,
        method="fixed" if bp is None else "percentage",
        amount=amount,
        percentage_bp=bp,
    )


def reasons(rules, salary, available=None, sent=0, single=PLENTY, daily=PLENTY):
    plan = plan_split(
        rules,
        salary,
        salary if available is None else available,
        Limits(single, daily, sent),
    )
    return [planned.skip_reason for planned in plan]


def test_random_plans_never_spend_too_much():
    rng = random.Random(5)

    for _ in range(2_000):
        salary = rng.randint(1, 10**6)
        available = rng.randint(0, salary)
        rules = [
            fake_rule(rng.randint(1, 10), bp=rng.randint(1, 10_000))
            if rng.random() < 0.5
            else fake_rule(rng.randint(1, 10), amount=rng.randint(1, salary))
            for _ in range(rng.randint(1, 8))
        ]
        plan = plan_split(
            rules, salary, available, Limits(PLENTY, PLENTY, 0)
        )
        used = sum(p.requested for p in plan if p.skip_reason is None)
        assert used <= available
        assert len(plan) == len(rules)


def test_percentages_round_down():
    # ₦1,000.01 in three parts and a bit: 100%.
    rules = [fake_rule(1, bp=b) for b in (3_333, 3_333, 3_333, 1)]

    plan = plan_split(rules, 100_001, 100_001, Limits(PLENTY, PLENTY, 0))

    assert sorted(p.requested for p in plan) == [10, 33_330, 33_330, 33_330]
    assert all(p.skip_reason is None for p in plan)


def test_a_share_too_small_to_send():
    assert reasons([fake_rule(bp=1)], 99) == ["amount_too_small"]


def test_limits_only_apply_to_beneficiaries():
    wallet = fake_rule(1, amount=600)
    first = fake_rule(2, amount=500, to="beneficiary")
    second = fake_rule(3, amount=501, to="beneficiary")
    third = fake_rule(4, amount=400, to="beneficiary")

    assert reasons(
        [third, second, first, wallet], 10_000, single=500, daily=1_000, sent=100
    ) == [None, None, "single_limit_exceeded", None]
    assert reasons([first, third], 10_000, daily=1_000, sent=101) == [
        None,
        "daily_limit_exceeded",
    ]


# --------------------------------------------------
# SALARY ARRIVES
# --------------------------------------------------

def test_the_worked_example(client, db, user, headers, provider):
    add_rule(
        db, user, add_wallet(db, user, "Rent"),
        amount=60_000 * NAIRA, priority=1,
    )
    mum = add_rule(
        db, user, add_beneficiary(db, user, "Mum"),
        amount=50_000 * NAIRA, priority=2,
    )
    add_rule(
        db, user, add_wallet(db, user, "Savings"), bp=2_500, priority=3
    )

    reference = pay(db, provider, user, 100_000 * NAIRA)
    assert send_webhook(client, reference).status_code == 200

    [execution] = executions(db, user)
    body = client.get(f"{URL}/{execution.id}", headers=headers).json()
    rows = [
        (
            row["rule_name"],
            row["requested_amount"] // NAIRA,
            row["available_amount"] // NAIRA,
            row["actual_amount"] // NAIRA,
            row["status"],
            row["reason"],
        )
        for row in body["allocations"]
    ]
    assert rows == [
        ("Rent", 60_000, 100_000, 60_000, "success", None),
        ("Mum", 50_000, 40_000, 0, "skipped", "insufficient_funds"),
        ("Savings", 25_000, 40_000, 25_000, "success", None),
    ]
    assert body["allocations"][1]["rule_id"] == str(mum.id)
    assert body["allocations"][1]["transaction_id"] is None
    assert body["allocations"][2]["percentage"] == "25"
    assert body["trigger"] == "auto"
    assert body["status"] == "partially_completed"
    assert body["completed_at"] is not None
    assert body["to_wallets"] == 85_000 * NAIRA
    assert body["to_beneficiaries"] == 0
    assert body["remaining"] == 15_000 * NAIRA
    assert balances(db, user) == (15_000 * NAIRA, 85_000 * NAIRA, 0)


def the_briefs_rules(db, user):
    add_rule(db, user, add_beneficiary(db, user, "Tithe"), bp=1_000, priority=1)
    for priority, (name, naira, add) in enumerate(
        [
            ("Mum", 100_000, add_beneficiary),
            ("Data", 50_000, add_wallet),
            ("Savings", 200_000, add_wallet),
        ],
        start=2,
    ):
        add_rule(
            db, user, add(db, user, name),
            amount=naira * NAIRA, priority=priority,
        )


def test_the_briefs_example(client, db, user, provider):
    the_briefs_rules(db, user)

    send_webhook(client, pay(db, provider, user, 600_000 * NAIRA))

    [execution] = executions(db, user)
    assert [a.status for a in allocations(db, execution)] == [
        "pending", "pending", "success", "success",
    ]
    # Money on its way isn't "arrived" yet.
    assert [a.actual_amount for a in allocations(db, execution)] == [
        0, 0, 50_000 * NAIRA, 200_000 * NAIRA,
    ]
    assert execution.status == "pending"
    assert execution.completed_at is None
    assert balances(db, user) == (
        190_000 * NAIRA, 250_000 * NAIRA, 160_000 * NAIRA,
    )


def test_the_briefs_example_with_todays_limits(
    client, db, user, provider, monkeypatch
):
    set_limits(monkeypatch, single=5_000_000, daily=20_000_000)
    the_briefs_rules(db, user)

    send_webhook(client, pay(db, provider, user, 600_000 * NAIRA))

    [execution] = executions(db, user)
    assert [a.reason for a in allocations(db, execution)] == [
        "single_limit_exceeded", "single_limit_exceeded", None, None,
    ]


def test_what_the_transactions_say(client, db, user, provider):
    wallet, mum = add_wallet(db, user), add_beneficiary(db, user)
    add_rule(db, user, wallet, amount=1_000, priority=1)
    add_rule(db, user, mum, amount=2_000, priority=2)

    send_webhook(client, pay(db, provider, user, 10_000))

    rows = db.scalars(
        select(Transaction)
        .where(Transaction.user_id == user.id, Transaction.type != "salary_in")
        .order_by(Transaction.amount)
    ).all()
    assert [
        (t.type, t.status, t.amount, t.wallet_id, t.beneficiary_id)
        for t in rows
    ] == [
        ("wallet_allocation", "success", 1_000, wallet.id, None),
        ("beneficiary_transfer", "pending", 2_000, None, mum.id),
    ]
    assert rows[0].completed_at is not None
    assert rows[1].completed_at is None
    assert (rows[1].source_name, rows[1].destination_name) == (
        "Salary account", "Mum",
    )


def test_every_rule_skipped_is_a_failed_split(
    client, db, user, headers, provider
):
    add_rule(db, user, add_wallet(db, user), amount=2_000)

    send_webhook(client, pay(db, provider, user, 1_000))

    [execution] = executions(db, user)
    assert execution.status == "failed"
    # It still counts as split.
    assert error_code(
        client.get(f"{URL}/preview", headers=headers)
    ) == "nothing_to_split"


def test_old_money_is_not_touched(client, db, user, provider):
    record(db, provider, user, 10_000)
    add_rule(db, user, add_wallet(db, user), amount=5_000)

    send_webhook(client, pay(db, provider, user, 4_000))

    [execution] = executions(db, user)
    assert execution.status == "failed"
    assert balances(db, user) == (14_000, 0, 0)


def test_only_active_rules_are_used(client, db, user, provider):
    add_rule(db, user, add_wallet(db, user, "On"), amount=1)
    add_rule(db, user, add_wallet(db, user, "Off"), amount=1, status="paused")
    add_rule(db, user, add_wallet(db, user, "New"), amount=1, status="draft")
    stranger = create_user(db)
    add_rule(db, stranger, add_wallet(db, stranger, "Theirs"), amount=1)

    send_webhook(client, pay(db, provider, user, 1_000))

    [execution] = executions(db, user)
    assert [a.rule_name for a in allocations(db, execution)] == ["On"]


# --------------------------------------------------
# NEVER TWICE
# --------------------------------------------------

def test_the_same_webhook_five_times(client, db, user, provider):
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    reference = pay(db, provider, user, 1_000)

    codes = [send_webhook(client, reference).status_code for _ in range(5)]

    assert codes == [200] * 5
    assert len(executions(db, user)) == 1
    assert balances(db, user) == (900, 100, 0)


def test_webhook_and_worker_at_the_same_moment(
    db, user, provider, monkeypatch
):
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    payin = record(db, provider, user, 1_000)
    slow_plan(monkeypatch)

    def split(session):
        return split_service.run_split(session, payin.id, "auto")[1]

    assert sorted(at_the_same_moment(split, split)) == [False, True]
    assert len(executions(db, user)) == 1
    assert balances(db, user) == (900, 100, 0)


def test_the_database_refuses_a_second_split(
    db, user, provider, monkeypatch
):
    """Even if our own check misses the first one."""
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    payin = record(db, provider, user, 1_000)
    first, _ = split_service.run_split(db, payin.id, "auto")

    real, answers = split_service.find_execution, [None]
    monkeypatch.setattr(
        split_service,
        "find_execution",
        lambda *args: answers.pop() if answers else real(*args),
    )
    second, created = split_service.run_split(db, payin.id, "manual")

    assert (second.id, created) == (first.id, False)
    assert balances(db, user) == (900, 100, 0)


def test_two_salaries_at_once_share_the_daily_limit(
    db, user, provider, monkeypatch
):
    """The second split must see what the first one sent."""
    set_limits(monkeypatch, daily=1_000)
    add_rule(db, user, add_beneficiary(db, user), amount=600)
    payins = [record(db, provider, user, 5_000) for _ in range(2)]
    slow_plan(monkeypatch)

    at_the_same_moment(
        *(
            lambda session, id_=payin.id: split_service.run_split(
                session, id_, "auto"
            )
            for payin in payins
        )
    )

    assert balances(db, user) == (9_400, 0, 600)
    assert sorted(e.status for e in executions(db, user)) == [
        "failed", "pending",
    ]


def test_a_split_and_a_move_at_the_same_moment(db, user, provider):
    wallet = add_wallet(db, user)
    add_rule(db, user, wallet, bp=10_000)
    split_service.run_split(db, record(db, provider, user, 1_000).id, "auto")
    payin = record(db, provider, user, 1_000)

    results = at_the_same_moment(
        lambda s: split_service.run_split(s, payin.id, "auto")[1],
        lambda s: wallet_service.move_to_salary(
            s, user, wallet.id, 700, "move-1", ClientInfo()
        ).amount,
    )

    assert sorted(results) == [True, 700]
    assert balances(db, user) == (700, 1_300, 0)


def test_a_wallet_cannot_be_archived_during_a_split(db, user):
    wallet = add_wallet(db, user)
    rule = SplitRule(destination_type="wallet", wallet_id=wallet.id)
    done = []

    def archive():
        with TestingSessionLocal() as session:
            wallet_service.archive_wallet(
                session, user, wallet.id, ClientInfo()
            )
            done.append(True)

    thread = threading.Thread(target=archive)
    with TestingSessionLocal() as session:
        split_service.load_destinations(session, [rule], lock=True)
        thread.start()
        thread.join(timeout=1)
        assert not done
    thread.join(timeout=20)

    assert done
    assert split_service.load_destinations(db, [rule], lock=True) == {}


# --------------------------------------------------
# WHAT STARTS A SPLIT, AND WHAT DOESN'T
# --------------------------------------------------

def test_no_rules_when_salary_arrives(client, db, user, headers, provider):
    reference = pay(db, provider, user, 1_000)
    send_webhook(client, reference)
    add_rule(db, user, add_wallet(db, user), bp=1_000)

    # Neither the worker nor a repeated webhook may surprise the user.
    run_worker()
    send_webhook(client, reference)
    assert executions(db, user) == []

    preview = client.get(f"{URL}/preview", headers=headers).json()
    ran = client.post(
        f"{URL}/run", headers=headers, json={"payin_id": preview["payin_id"]}
    )
    assert ran.status_code == 201
    assert ran.json()["trigger"] == "manual"


def test_rules_paused_before_the_split(db, user, provider):
    rule = add_rule(db, user, add_wallet(db, user), bp=1_000)
    payin = record(db, provider, user)
    assert is_due(db, payin)
    rule.status = "paused"
    db.commit()

    run_worker()

    assert executions(db, user) == []
    assert not is_due(db, payin)


def test_unverified_users_are_never_split(db, user, provider):
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    waiting = record(db, provider, user)
    db.scalar(
        select(KycVerification).where(KycVerification.user_id == user.id)
    ).status = "reverification_required"
    db.commit()

    run_worker()
    later = record(db, provider, user)

    assert executions(db, user) == []
    # The worker doesn't keep trying.
    assert not is_due(db, waiting)
    assert not is_due(db, later)


def test_an_edit_just_before_the_split_counts(db, user, provider):
    """The same session has already read the old rule."""
    rule = add_rule(db, user, add_wallet(db, user), amount=100)
    payin = record(db, provider, user, 1_000)
    with TestingSessionLocal() as other:
        other.get(SplitRule, rule.id).amount = 200
        other.commit()

    split_service.run_split(db, payin.id, "auto")

    assert balances(db, user) == (800, 200, 0)


def test_an_error_halfway_leaves_nothing(
    client, db, user, provider, monkeypatch, caplog
):
    add_rule(db, user, add_wallet(db, user, "A"), amount=1, priority=1)
    add_rule(db, user, add_wallet(db, user, "B"), amount=2, priority=2)
    real = split_service.move_money

    def explode_on_the_second(db, user, planned, destination):
        if planned.rule.priority == 2:
            raise RuntimeError("boom")
        return real(db, user, planned, destination)

    monkeypatch.setattr(split_service, "move_money", explode_on_the_second)
    reference = pay(db, provider, user, 1_000)

    # The salary is safe, so Paystack is told all is well.
    assert send_webhook(client, reference).status_code == 200

    payin = salary_service.find_salary(db, reference)
    assert executions(db, user) == []
    assert balances(db, user) == (1_000, 0, 0)
    assert is_due(db, payin)
    assert payin.reference in caplog.text

    # The worker finishes the job.
    monkeypatch.setattr(split_service, "move_money", real)
    run_worker()
    assert balances(db, user) == (997, 3, 0)
    assert not is_due(db, payin)


def test_the_daily_limit_is_a_lagos_day(db, user, provider, monkeypatch):
    set_limits(monkeypatch, daily=1_000)
    add_rule(db, user, add_beneficiary(db, user), amount=600)

    def split():
        payin = record(db, provider, user, 5_000)
        execution, _ = split_service.run_split(db, payin.id, "auto")
        return allocations(db, execution)[0]

    first = db.get(Transaction, split().transaction_id)
    first.created_at = lagos_midnight(lagos_today())
    db.commit()
    assert split().reason == "daily_limit_exceeded"

    first.created_at -= timedelta(seconds=1)
    db.commit()
    assert split().reason is None


def test_failed_transfers_do_not_use_up_the_limit(
    db, user, provider, monkeypatch
):
    set_limits(monkeypatch, daily=1_000)
    for status in ("failed", "reversed"):
        db.add(
            Transaction(
                user_id=user.id,
                reference=uuid4().hex,
                type="beneficiary_transfer",
                status=status,
                amount=900,
            )
        )
    db.commit()

    assert split_service.sent_today(db, user) == 0


# --------------------------------------------------
# THE WORKER
# --------------------------------------------------

def test_the_worker_lets_the_webhook_go_first(db, user, provider):
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    payin = record(db, provider, user, 1_000)

    run_worker(older_than=timedelta(minutes=1))
    assert executions(db, user) == []

    payin.created_at -= timedelta(minutes=2)
    db.commit()
    run_worker(older_than=timedelta(minutes=1))
    assert [e.trigger for e in executions(db, user)] == ["auto"]


def test_one_bad_salary_does_not_stop_the_others(
    db, user, provider, monkeypatch
):
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    bad = record(db, provider, user, 1_000)
    good = record(db, provider, user, 1_000)
    real = split_service.run_split

    def run_split(session, payin_id, trigger):
        if payin_id == bad.id:
            raise RuntimeError("boom")
        return real(session, payin_id, trigger)

    monkeypatch.setattr(split_service, "run_split", run_split)
    run_worker()

    assert [e.payin_id for e in executions(db, user)] == [good.id]
    assert is_due(db, bad)


def test_run_the_jobs_once(monkeypatch):
    ran = []

    def broken(_):
        raise RuntimeError("boom")

    def fine(_):
        ran.append(True)

    monkeypatch.setattr(worker, "JOBS", [broken, fine])
    monkeypatch.setattr(sys, "argv", ["worker", "--once"])

    worker.main()

    assert ran == [True]


# --------------------------------------------------
# PREVIEW AND RUN NOW
# --------------------------------------------------

def test_splits_need_a_login_and_kyc(client, db):
    headers = login(client, create_user(db, verified=False))
    body = {"payin_id": str(uuid4())}

    assert client.get(URL).status_code == 401
    assert client.get(f"{URL}/{uuid4()}").status_code == 401
    assert client.get(f"{URL}/preview").status_code == 401
    assert client.post(f"{URL}/run", json=body).status_code == 401
    for response in (
        client.get(f"{URL}/preview", headers=headers),
        client.post(f"{URL}/run", headers=headers, json=body),
    ):
        assert response.status_code == 403
        assert error_code(response) == "kyc_required"
    assert client.get(URL, headers=headers).json()["items"] == []


def test_preview_changes_nothing_and_tells_the_truth(
    client, db, user, headers, provider
):
    first = record(db, provider, user, 10_000)
    record(db, provider, user, 20_000)
    rent = add_rule(db, user, add_wallet(db, user), bp=1_250, priority=1)
    add_rule(db, user, add_beneficiary(db, user), amount=9_000, priority=2)

    preview = client.get(f"{URL}/preview", headers=headers).json()

    assert preview.pop("received_at") is not None
    planned = preview.pop("rules")
    assert preview == {
        "payin_id": str(first.id),
        "salary_amount": 10_000,
        "remaining": 8_750,
        "more_waiting": 1,
    }
    assert planned[0] == {
        "rule_id": str(rent.id),
        "rule_name": "Rent",
        "destination_type": "wallet",
        "destination_name": "Rent",
        "method": "percentage",
        "amount": None,
        "percentage": "12.5",
        "priority": 1,
        "requested_amount": 1_250,
        "available_amount": 10_000,
        "reason": None,
    }
    assert planned[1]["reason"] == "insufficient_funds"
    assert executions(db, user) == []
    assert balances(db, user) == (30_000, 0, 0)

    ran = client.post(
        f"{URL}/run", headers=headers, json={"payin_id": str(first.id)}
    ).json()
    assert ran["remaining"] == preview["remaining"]
    assert [
        {key: row[key] for key in planned[0]} for row in ran["allocations"]
    ] == planned


def test_nothing_to_preview(client, db, user, headers, provider):
    empty = client.get(f"{URL}/preview", headers=headers)
    assert empty.status_code == 404
    assert error_code(empty) == "nothing_to_split"

    payin = record(db, provider, user)
    for response in (
        client.get(f"{URL}/preview", headers=headers),
        client.post(
            f"{URL}/run", headers=headers, json={"payin_id": str(payin.id)}
        ),
    ):
        assert response.status_code == 409
        assert error_code(response) == "no_active_rules"


def test_a_double_tap_gives_the_same_split(
    client, db, user, headers, provider
):
    payin = record(db, provider, user, 1_000)
    add_rule(db, user, add_wallet(db, user), bp=1_000)
    body = {"payin_id": str(payin.id)}

    first = client.post(f"{URL}/run", headers=headers, json=body)
    second = client.post(f"{URL}/run", headers=headers, json=body)

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json() == second.json()
    assert balances(db, user) == (900, 100, 0)
    assert db.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.user_id == user.id,
            AuditEvent.action == "split_executed",
        )
    ) == 1


def test_only_my_own_salary(client, db, user, headers, provider):
    stranger = create_user(db)
    wallet = add_wallet(db, stranger)
    add_rule(db, stranger, wallet, bp=1_000)
    theirs = record(db, provider, stranger, 1_000)
    execution, _ = split_service.run_split(db, theirs.id, "auto")
    # A payment of mine that isn't a salary.
    mine = add_wallet(db, user)
    add_rule(db, user, mine, bp=1_000)
    split_service.run_split(db, record(db, provider, user).id, "auto")
    not_salary = db.scalar(
        select(Transaction.id).where(Transaction.wallet_id == mine.id)
    )

    for payin_id in (theirs.id, not_salary, uuid4()):
        response = client.post(
            f"{URL}/run", headers=headers, json={"payin_id": str(payin_id)}
        )
        assert response.status_code == 404
        assert error_code(response) == "payin_not_found"

    hidden = client.get(f"{URL}/{execution.id}", headers=headers)
    assert hidden.status_code == 404
    assert error_code(hidden) == "split_not_found"
    assert client.get(URL, headers=headers).json()["total"] == 1


# --------------------------------------------------
# HISTORY
# --------------------------------------------------

def test_history_does_not_change_when_the_rule_does(
    client, db, user, headers, provider
):
    rule = add_rule(db, user, add_wallet(db, user), bp=1_000)
    record(db, provider, user, 1_000)
    run_worker()
    [execution] = executions(db, user)
    url = f"{URL}/{execution.id}"
    before = client.get(url, headers=headers).json()

    client.patch(
        f"/api/v1/split-rules/{rule.id}",
        headers=headers,
        json={"name": "New", "method": "fixed", "amount": 5, "priority": 1},
    )
    client.delete(f"/api/v1/split-rules/{rule.id}", headers=headers)

    assert client.get(url, headers=headers).json() == before


def test_list_newest_first(client, db, user, headers, provider):
    add_rule(db, user, add_wallet(db, user), bp=1_000, priority=1)
    add_rule(db, user, add_beneficiary(db, user), bp=2_000, priority=2)
    for number in range(21):
        payin = record(db, provider, user, 1_000 + number * 10)
        split_service.run_split(db, payin.id, "auto")

    first = client.get(URL, headers=headers).json()
    second = client.get(f"{URL}?page=2", headers=headers).json()

    assert (first["total"], len(first["items"])) == (21, 20)
    assert len(second["items"]) == 1
    newest = first["items"][0]
    assert (
        newest["salary_amount"],
        newest["to_wallets"],
        newest["to_beneficiaries"],
        newest["remaining"],
    ) == (1_200, 120, 240, 840)
    assert "allocations" not in newest
    assert second["items"][0]["salary_amount"] == 1_000


def test_rules_show_what_they_sent_this_month(
    client, db, user, headers, provider
):
    rule = add_rule(db, user, add_wallet(db, user), bp=1_000, priority=1)
    big = add_rule(db, user, add_wallet(db, user), amount=5_000, priority=2)
    for _ in range(3):
        record(db, provider, user, 1_000)
    run_worker()
    old = executions(db, user)[0]
    old.created_at = lagos_midnight(
        lagos_today().replace(day=1)
    ) - timedelta(seconds=1)
    db.commit()

    listed = client.get("/api/v1/split-rules", headers=headers).json()
    one = client.get(f"/api/v1/split-rules/{rule.id}", headers=headers)

    assert {
        r["id"]: r["allocated_this_month"] for r in listed["items"]
    } == {str(rule.id): 200, str(big.id): 0}
    assert one.json()["allocated_this_month"] == 200


# --------------------------------------------------
# THE DATABASE REFUSES BROKEN SPLITS TOO
# --------------------------------------------------

@pytest.mark.parametrize(
    "change",
    [
        {"status": "skipped"},
        {"status": "success", "transaction_id": None},
        {"actual_amount": 101},
        {"status": "done"},
    ],
    ids=str,
)
def test_database_checks(db, user, provider, change):
    rule = add_rule(db, user, add_wallet(db, user), amount=100)
    payin = record(db, provider, user, 1_000)
    execution, _ = split_service.run_split(db, payin.id, "auto")
    [allocation] = allocations(db, execution)
    assert allocation.rule_id == rule.id

    for field, value in change.items():
        setattr(allocation, field, value)
    with pytest.raises(IntegrityError):
        db.flush()


def test_run_split_refuses_an_unknown_payment(db):
    with pytest.raises(AppError) as error:
        split_service.run_split(db, uuid4(), "auto")

    assert error.value.code == "payin_not_found"
