"""Ledger tests: journals, balances, locking and GET /balances."""

import re
import threading
import time
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.security import hash_password
from app.models.destination import Wallet
from app.models.ledger import LedgerAccount, LedgerEntry
from app.models.transaction import Transaction
from app.models.user import User
from app.services.ledger import (
    InsufficientFunds,
    check_ledger,
    get_balance,
    get_or_create_account,
    new_reference,
    post_journal,
)
from tests.conftest import TestingSessionLocal

PASSWORD = "Ledger123"
# Hashing is slow on purpose, so do it once.
PASSWORD_HASH = hash_password(PASSWORD)


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def create_user(db):
    user = User(
        first_name="Paul",
        last_name="Clarke",
        email=f"ledger_{uuid4().hex[:12]}@example.com",
        password_hash=PASSWORD_HASH,
        role="user",
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )
    db.add(user)
    db.commit()
    return user


def create_wallet(db, user):
    wallet = Wallet(
        user_id=user.id,
        name="Rent",
        category="rent",
        accent_color="green",
    )
    db.add(wallet)
    db.flush()
    return wallet


def create_transaction(db, user, amount, type_="salary_in", status="success"):
    transaction = Transaction(
        user_id=user.id,
        reference=new_reference(),
        type=type_,
        status=status,
        amount=amount,
    )
    db.add(transaction)
    db.flush()
    return transaction


class Accounts:
    """A user's accounts, plus PaySplit's own."""

    def __init__(self, db):
        self.user = create_user(db)
        self.salary = get_or_create_account(db, "salary", self.user.id)
        self.wallet = get_or_create_account(
            db, "wallet", self.user.id, create_wallet(db, self.user).id
        )
        self.in_transit = get_or_create_account(db, "payouts_in_transit")
        self.provider = get_or_create_account(db, "provider_balance")
        self.fees = get_or_create_account(db, "provider_fees")
        db.commit()


def pay_salary(db, accounts, amount):
    transaction = create_transaction(db, accounts.user, amount)
    post_journal(
        db,
        transaction,
        "post",
        [
            (accounts.provider, "debit", amount),
            (accounts.salary, "credit", amount),
        ],
    )
    db.commit()
    return transaction


def run_together(*jobs):
    """Run each job in its own thread and session. Returns the results."""
    results = []

    def run(job):
        session = TestingSessionLocal()
        try:
            results.append(job(session))
            session.commit()
        except (InsufficientFunds, OperationalError) as exc:
            session.rollback()
            results.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(results) == len(jobs)
    return results


@pytest.fixture
def accounts(db):
    return Accounts(db)


@pytest.fixture(autouse=True)
def ledger_stays_healthy(db):
    yield
    db.rollback()
    assert check_ledger(db) == []


# --------------------------------------------------
# JOURNALS AND BALANCES
# --------------------------------------------------

def test_guide_example_gives_the_five_balances(db, accounts):
    # PaySplit's own accounts are shared by every test, so compare changes.
    shared = [accounts.in_transit, accounts.provider, accounts.fees]
    before = [get_balance(db, account) for account in shared]

    salary = create_transaction(db, accounts.user, 100_000)
    post_journal(
        db,
        salary,
        "post",
        [
            (accounts.provider, "debit", 100_000),
            (accounts.salary, "credit", 100_000),
            (accounts.fees, "debit", 1_000),
            (accounts.provider, "credit", 1_000),
        ],
    )
    to_wallet = create_transaction(
        db, accounts.user, 30_000, "wallet_allocation"
    )
    post_journal(
        db,
        to_wallet,
        "post",
        [
            (accounts.salary, "debit", 30_000),
            (accounts.wallet, "credit", 30_000),
        ],
    )
    to_brother = create_transaction(
        db, accounts.user, 20_000, "beneficiary_transfer", "pending"
    )
    post_journal(
        db,
        to_brother,
        "post",
        [
            (accounts.salary, "debit", 20_000),
            (accounts.in_transit, "credit", 20_000),
        ],
    )
    db.commit()

    assert get_balance(db, accounts.salary) == 50_000
    assert get_balance(db, accounts.wallet) == 30_000

    after = [get_balance(db, account) for account in shared]
    changes = [new - old for new, old in zip(after, before, strict=True)]
    assert changes == [20_000, 99_000, 1_000]


@pytest.mark.parametrize(
    ("debit", "credit"),
    [(1_000, 999), (999, 1_000), (0, 0), (-500, -500)],
)
def test_bad_amounts_are_refused(db, accounts, debit, credit):
    transaction = create_transaction(db, accounts.user, 1_000)

    with pytest.raises(ValueError):
        post_journal(
            db,
            transaction,
            "post",
            [
                (accounts.provider, "debit", debit),
                (accounts.salary, "credit", credit),
            ],
        )

    assert get_balance(db, accounts.salary) == 0


def test_a_misspelled_side_is_refused(db, accounts):
    transaction = create_transaction(db, accounts.user, 1_000)

    with pytest.raises(ValueError):
        post_journal(
            db,
            transaction,
            "post",
            [
                (accounts.provider, "debit", 1_000),
                (accounts.salary, "credit", 1_000),
                (accounts.wallet, "Credit", 1_000),
            ],
        )


def test_same_step_cannot_be_posted_twice(db, accounts):
    transaction = pay_salary(db, accounts, 1_000)

    with pytest.raises(IntegrityError):
        post_journal(
            db,
            transaction,
            "post",
            [
                (accounts.provider, "debit", 1_000),
                (accounts.salary, "credit", 1_000),
            ],
        )

    db.rollback()
    assert get_balance(db, accounts.salary) == 1_000


def test_overspending_writes_nothing(db, accounts):
    pay_salary(db, accounts, 1_000)
    transaction = create_transaction(
        db, accounts.user, 1_001, "wallet_allocation"
    )

    with pytest.raises(InsufficientFunds):
        post_journal(
            db,
            transaction,
            "post",
            [
                (accounts.salary, "debit", 1_001),
                (accounts.wallet, "credit", 1_001),
            ],
        )

    # Commit on purpose: nothing may be waiting in the session.
    db.commit()
    assert get_balance(db, accounts.salary) == 1_000
    assert get_balance(db, accounts.wallet) == 0


def test_two_debits_in_one_journal_are_added_up(db, accounts):
    pay_salary(db, accounts, 1_000)
    transaction = create_transaction(
        db, accounts.user, 1_200, "wallet_allocation"
    )

    with pytest.raises(InsufficientFunds):
        post_journal(
            db,
            transaction,
            "post",
            [
                (accounts.salary, "debit", 600),
                (accounts.salary, "debit", 600),
                (accounts.wallet, "credit", 1_200),
            ],
        )


@pytest.mark.parametrize("change", ["update", "delete"])
def test_entries_cannot_be_changed(db, accounts, change):
    pay_salary(db, accounts, 1_000)
    entry = db.scalar(
        select(LedgerEntry).where(LedgerEntry.account_id == accounts.salary.id)
    )

    if change == "update":
        entry.amount = 5
    else:
        db.delete(entry)

    with pytest.raises(RuntimeError, match="can't be changed"):
        db.commit()

    db.rollback()
    assert get_balance(db, accounts.salary) == 1_000


def test_check_ledger_finds_a_broken_journal(db, accounts):
    transaction = pay_salary(db, accounts, 1_000)
    journal = post_journal(
        db,
        transaction,
        "settle",
        [
            (accounts.provider, "debit", 1),
            (accounts.salary, "credit", 1),
        ],
    )
    # Go around post_journal, as a bug might. Never committed.
    db.add(
        LedgerEntry(
            journal_id=journal.id,
            account_id=accounts.salary.id,
            direction="credit",
            amount=7,
        )
    )
    db.flush()

    problems = check_ledger(db)

    assert len(problems) == 2
    assert str(journal.id) in problems[0]


# --------------------------------------------------
# DATABASE RULES
# --------------------------------------------------

def test_salary_provider_reference_is_unique(db, accounts):
    provider_reference = f"ps_{uuid4().hex}"
    create_transaction(
        db, accounts.user, 100
    ).provider_reference = provider_reference
    db.commit()

    second = create_transaction(db, accounts.user, 100)
    second.provider_reference = provider_reference

    with pytest.raises(IntegrityError):
        db.flush()


def test_a_salary_account_needs_an_owner(db):
    db.add(LedgerAccount(kind="salary"))

    with pytest.raises(IntegrityError):
        db.flush()


def test_accounts_are_made_once(db, accounts):
    again = get_or_create_account(db, "salary", accounts.user.id)

    assert again.id == accounts.salary.id


def test_reference_format():
    references = {new_reference() for _ in range(200)}

    assert len(references) == 200
    assert all(
        re.fullmatch(r"pay-\d{8}-[0-9a-f]{12}", reference)
        for reference in references
    )


# --------------------------------------------------
# TWO THINGS AT ONCE
# --------------------------------------------------

def move(accounts, source, destination, amount, wait_before=0, hold=0):
    def job(session):
        time.sleep(wait_before)
        transaction = create_transaction(
            session, accounts.user, amount, "wallet_allocation"
        )
        post_journal(
            session,
            transaction,
            "post",
            [(source, "debit", amount), (destination, "credit", amount)],
        )
        time.sleep(hold)
        return "done"

    return job


def test_only_one_request_spends_the_last_money(db, accounts):
    pay_salary(db, accounts, 300)
    spend = move(
        accounts, accounts.salary, accounts.wallet, 300, hold=0.2
    )

    results = run_together(spend, spend)

    assert results.count("done") == 1
    assert sum(isinstance(r, InsufficientFunds) for r in results) == 1
    assert get_balance(db, accounts.salary) == 0
    assert get_balance(db, accounts.wallet) == 300


def test_opposite_moves_do_not_deadlock(db, accounts):
    # The bad case: the wallet's id sorts before the salary account's.
    wallet = LedgerAccount(
        id=UUID(int=uuid4().int >> 64),
        kind="wallet",
        user_id=accounts.user.id,
        wallet_id=create_wallet(db, accounts.user).id,
    )
    db.add(wallet)
    db.commit()
    assert wallet.id < accounts.salary.id

    pay_salary(db, accounts, 1_000)
    assert run_together(
        move(accounts, accounts.salary, wallet, 100)
    ) == ["done"]

    def split(session):
        # The split engine will lock the salary account up front.
        session.scalar(
            select(LedgerAccount)
            .where(LedgerAccount.id == accounts.salary.id)
            .with_for_update()
        )
        time.sleep(0.5)
        return move(accounts, accounts.salary, wallet, 50)(session)

    results = run_together(
        split,
        move(accounts, wallet, accounts.salary, 50, wait_before=0.2),
    )

    assert results == ["done", "done"]
    assert get_balance(db, accounts.salary) == 900
    assert get_balance(db, wallet) == 100


def test_two_requests_make_one_account(db):
    user = create_user(db)

    def job(session):
        account_id = get_or_create_account(session, "salary", user.id).id
        time.sleep(0.2)
        return account_id

    results = run_together(job, job)

    assert isinstance(results[0], UUID)
    assert results[0] == results[1]


# --------------------------------------------------
# GET /balances
# --------------------------------------------------

def login(client, user):
    response = client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_balances_need_a_login(client):
    assert client.get("/api/v1/balances").status_code == 401


def test_new_user_has_zero_balances(client, db):
    user = create_user(db)

    response = client.get("/api/v1/balances", headers=login(client, user))

    assert response.status_code == 200
    assert response.json() == {
        "currency": "NGN",
        "salary": 0,
        "wallets_total": 0,
        "in_transit": 0,
    }


def test_balances_show_only_the_users_own_money(client, db, accounts):
    pay_salary(db, accounts, 1_000)
    run_together(move(accounts, accounts.salary, accounts.wallet, 250))

    second_wallet = get_or_create_account(
        db, "wallet", accounts.user.id, create_wallet(db, accounts.user).id
    )
    db.commit()
    run_together(move(accounts, accounts.salary, second_wallet, 50))

    # pending and retrying count as in transit. Failed doesn't.
    for status, amount in [("pending", 100), ("retrying", 20), ("failed", 5)]:
        transaction = create_transaction(
            db, accounts.user, amount, "beneficiary_transfer", status
        )
        lines = [
            (accounts.salary, "debit", amount),
            (accounts.in_transit, "credit", amount),
        ]
        post_journal(db, transaction, "post", lines)
        if status == "failed":
            post_journal(
                db,
                transaction,
                "return",
                [
                    (accounts.in_transit, "debit", amount),
                    (accounts.salary, "credit", amount),
                ],
            )
    db.commit()

    other = Accounts(db)
    pay_salary(db, other, 777)

    mine = client.get(
        "/api/v1/balances", headers=login(client, accounts.user)
    )
    theirs = client.get("/api/v1/balances", headers=login(client, other.user))

    assert mine.json() == {
        "currency": "NGN",
        "salary": 580,
        "wallets_total": 300,
        "in_transit": 120,
    }
    assert theirs.json()["salary"] == 777
    assert theirs.json()["in_transit"] == 0
