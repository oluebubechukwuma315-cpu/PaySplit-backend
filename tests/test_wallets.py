"""Wallets, and moving their money back to salary."""

import threading
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

import app.services.wallet as wallet_service
from app.core.client import ClientInfo
from app.models.audit_event import AuditEvent
from app.models.destination import Wallet
from app.models.transaction import Transaction
from app.schemas.wallet import WalletCreateRequest
from app.services.ledger import (
    check_ledger,
    get_or_create_account,
    get_user_balances,
    new_reference,
    post_journal,
)
from app.services.wallet import create_wallet, move_to_salary
from tests.conftest import TestingSessionLocal, engine
from tests.helpers import create_user, login

URL = "/api/v1/wallets"
RENT = {"name": "Rent", "category": "rent", "accent_color": "green"}


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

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


@pytest.fixture
def wallet_id(db, user):
    return create_wallet(
        db, user, WalletCreateRequest(**RENT), ClientInfo()
    ).id


def fund(db, user, wallet_id, amount):
    """Salary comes in and all of it goes to the wallet."""
    salary = get_or_create_account(db, "salary", user.id)
    wallet = get_or_create_account(db, "wallet", user.id, wallet_id)
    provider = get_or_create_account(db, "provider_balance")

    for type_, wallet_ref, lines in (
        ("salary_in", None, [(provider, "debit"), (salary, "credit")]),
        ("wallet_allocation", wallet_id, [(salary, "debit"), (wallet, "credit")]),
    ):
        transaction = Transaction(
            user_id=user.id,
            reference=new_reference(),
            type=type_,
            status="success",
            amount=amount,
            wallet_id=wallet_ref,
        )
        db.add(transaction)
        db.flush()
        post_journal(
            db,
            transaction,
            "post",
            [(account, side, amount) for account, side in lines],
        )
    db.commit()


def move(client, headers, wallet_id, amount, key="unique"):
    key = str(uuid4()) if key == "unique" else key
    extra = {} if key is None else {"Idempotency-Key": key}
    return client.post(
        f"{URL}/{wallet_id}/move",
        headers={**headers, **extra},
        json={"amount": amount},
    )


def balances(db, user):
    db.rollback()
    found = get_user_balances(db, user)
    return found.salary, found.wallets_total


def moves(db, user):
    db.rollback()
    return db.scalars(
        select(Transaction).where(
            Transaction.user_id == user.id,
            Transaction.type == "wallet_to_salary",
        )
    ).all()


def error_code(response):
    return response.json()["error"]["code"]


# --------------------------------------------------
# CREATE AND READ
# --------------------------------------------------

def test_wallets_need_a_login(client):
    url = f"{URL}/{uuid4()}"

    assert client.get(URL).status_code == 401
    assert client.post(URL, json=RENT).status_code == 401
    assert client.get(url).status_code == 401
    assert client.patch(url, json={}).status_code == 401
    assert client.delete(url).status_code == 401
    assert client.post(f"{url}/move", json={"amount": 1}).status_code == 401


def test_create_before_kyc(client, db):
    user = create_user(db, verified=False)

    response = client.post(
        URL,
        headers=login(client, user),
        json={
            "name": "  Dec Trip Fund ",
            "category": "travel",
            "accent_color": "green",
            "target_amount": 250_000_000,
            "description": "",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body.pop("id")
    assert body.pop("created_at")
    assert body == {
        "name": "Dec Trip Fund",
        "category": "travel",
        "accent_color": "green",
        "description": None,
        "balance": 0,
        "target_amount": 250_000_000,
        "progress_percent": 0,
        "total_allocated": 0,
        "total_moved_back": 0,
        "rule": None,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 61},
        {"name": "a\x00b"},
        {"category": "vacation"},
        {"accent_color": "pink"},
        {"target_amount": 0},
        {"target_amount": 10.5},
        {"description": "x" * 201},
    ],
    ids=str,
)
def test_bad_wallets_are_refused(client, headers, change):
    response = client.post(URL, headers=headers, json={**RENT, **change})

    assert response.status_code == 422


def test_detail_shows_the_money(client, db, user, headers, wallet_id):
    client.patch(
        f"{URL}/{wallet_id}", headers=headers, json={"target_amount": 300_000}
    )
    fund(db, user, wallet_id, 100_000)
    fund(db, user, wallet_id, 161_000)
    move(client, headers, wallet_id, 61_000)

    body = client.get(f"{URL}/{wallet_id}", headers=headers).json()

    assert body["balance"] == 200_000
    assert body["total_allocated"] == 261_000
    assert body["total_moved_back"] == 61_000
    # 66.67, rounded down.
    assert body["progress_percent"] == 66


def test_progress_stops_at_100(client, db, user, headers, wallet_id):
    client.patch(
        f"{URL}/{wallet_id}", headers=headers, json={"target_amount": 100}
    )
    fund(db, user, wallet_id, 5_000)

    body = client.get(f"{URL}/{wallet_id}", headers=headers).json()

    assert body["progress_percent"] == 100


def test_list_shows_only_my_wallets_with_balances(
    client, db, user, headers, wallet_id
):
    second = client.post(
        URL, headers=headers, json={**RENT, "name": "Savings"}
    ).json()["id"]
    other = create_user(db)
    create_wallet(db, other, WalletCreateRequest(**RENT), ClientInfo())
    fund(db, user, wallet_id, 700)

    body = client.get(URL, headers=headers).json()

    assert [(w["id"], w["balance"]) for w in body] == [
        (str(wallet_id), 700),
        (second, 0),
    ]
    assert body[0]["progress_percent"] is None


def test_list_does_not_query_once_per_wallet(client, headers):
    def count_queries():
        statements = []

        def note(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", note)
        try:
            assert client.get(URL, headers=headers).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", note)
        return len(statements)

    client.post(URL, headers=headers, json=RENT)
    with_one = count_queries()
    for _ in range(5):
        client.post(URL, headers=headers, json=RENT)

    assert count_queries() == with_one


# --------------------------------------------------
# SOMEONE ELSE'S WALLET
# --------------------------------------------------

def test_other_peoples_wallets_do_not_exist(client, db, user, wallet_id):
    fund(db, user, wallet_id, 1_000)
    stranger = login(client, create_user(db))
    url = f"{URL}/{wallet_id}"

    responses = [
        client.get(url, headers=stranger),
        client.patch(url, headers=stranger, json={"name": "Mine"}),
        client.delete(url, headers=stranger),
        move(client, stranger, wallet_id, 1_000),
    ]

    assert [r.status_code for r in responses] == [404] * 4
    assert {error_code(r) for r in responses} == {"wallet_not_found"}
    assert balances(db, user) == (0, 1_000)


# --------------------------------------------------
# EDIT AND DELETE
# --------------------------------------------------

def test_edit_changes_only_what_is_sent(client, headers, wallet_id):
    url = f"{URL}/{wallet_id}"
    client.patch(
        url,
        headers=headers,
        json={"target_amount": 500, "description": "For January"},
    )

    body = client.patch(url, headers=headers, json={"name": "House"}).json()

    assert body["name"] == "House"
    assert body["category"] == "rent"
    assert body["target_amount"] == 500
    assert body["description"] == "For January"


def test_null_clears_a_target_but_not_a_name(client, headers, wallet_id):
    url = f"{URL}/{wallet_id}"
    client.patch(url, headers=headers, json={"target_amount": 500})

    cleared = client.patch(url, headers=headers, json={"target_amount": None})
    refused = client.patch(url, headers=headers, json={"name": None})

    assert cleared.json()["target_amount"] is None
    assert refused.status_code == 422


def test_a_wallet_with_money_cannot_be_deleted(
    client, db, user, headers, wallet_id
):
    fund(db, user, wallet_id, 100)

    response = client.delete(f"{URL}/{wallet_id}", headers=headers)

    assert response.status_code == 409
    assert error_code(response) == "wallet_not_empty"
    assert len(client.get(URL, headers=headers).json()) == 1


def test_an_empty_wallet_is_hidden_but_its_history_stays(
    client, db, user, headers, wallet_id
):
    fund(db, user, wallet_id, 100)
    move(client, headers, wallet_id, 100)

    response = client.delete(f"{URL}/{wallet_id}", headers=headers)

    assert response.status_code == 204
    assert client.get(URL, headers=headers).json() == []
    assert client.get(f"{URL}/{wallet_id}", headers=headers).status_code == 404
    assert client.delete(f"{URL}/{wallet_id}", headers=headers).status_code == (
        404
    )
    db.rollback()
    assert db.get(Wallet, wallet_id).archived_at is not None
    assert [m.wallet_id for m in moves(db, user)] == [wallet_id]


def test_deleting_waits_for_money_on_its_way_in(
    client, db, user, headers, wallet_id
):
    """A wallet can't be deleted while a movement into it is unfinished."""
    session = TestingSessionLocal()
    session.add(
        Transaction(
            user_id=user.id,
            reference=new_reference(),
            type="wallet_allocation",
            status="success",
            amount=100,
            wallet_id=wallet_id,
        )
    )
    session.flush()
    responses = []

    thread = threading.Thread(
        target=lambda: responses.append(
            client.delete(f"{URL}/{wallet_id}", headers=headers)
        )
    )
    thread.start()
    thread.join(timeout=1)
    still_waiting = thread.is_alive()
    session.rollback()
    session.close()
    thread.join(timeout=20)

    assert still_waiting
    assert responses[0].status_code == 204


# --------------------------------------------------
# MOVE BACK TO SALARY
# --------------------------------------------------

def test_move_needs_kyc(client, db):
    user = create_user(db, verified=False)
    headers = login(client, user)
    wallet_id = client.post(URL, headers=headers, json=RENT).json()["id"]

    response = move(client, headers, wallet_id, 100)

    assert response.status_code == 403
    assert error_code(response) == "kyc_required"


def test_move(client, db, user, headers, wallet_id):
    fund(db, user, wallet_id, 1_000)

    response = move(client, headers, wallet_id, 400)

    assert response.status_code == 201
    body = response.json()
    assert body["type"] == "wallet_to_salary"
    assert body["status"] == "success"
    assert (body["amount"], body["fee"]) == (400, 0)
    assert body["source_name"] == "Rent"
    assert body["destination_name"] == "Salary account"
    assert balances(db, user) == (400, 600)
    assert db.scalar(
        select(func.count()).select_from(AuditEvent).where(
            AuditEvent.user_id == user.id,
            AuditEvent.action == "wallet_moved_to_salary",
            AuditEvent.ip.is_not(None),
        )
    ) == 1


def test_moving_too_much_changes_nothing(
    client, db, user, headers, wallet_id
):
    fund(db, user, wallet_id, 1_000)

    response = move(client, headers, wallet_id, 1_001)

    assert response.status_code == 409
    assert error_code(response) == "insufficient_funds"
    assert balances(db, user) == (0, 1_000)
    assert moves(db, user) == []


def test_a_refused_key_can_be_used_again(client, db, user, headers, wallet_id):
    assert move(client, headers, wallet_id, 100, key="k").status_code == 409

    fund(db, user, wallet_id, 100)

    assert move(client, headers, wallet_id, 100, key="k").status_code == 201


@pytest.mark.parametrize("amount", [0, -1, 1.5, "abc", 10**12 + 1])
def test_bad_amounts_are_refused(client, headers, wallet_id, amount):
    assert move(client, headers, wallet_id, amount).status_code == 422


@pytest.mark.parametrize("key", [None, "", "   ", "x" * 65])
def test_a_key_is_required(client, headers, wallet_id, key):
    response = move(client, headers, wallet_id, 100, key=key)

    assert response.status_code == 422
    assert error_code(response) == "idempotency_key_required"


def test_the_same_key_moves_once(client, db, user, headers, wallet_id):
    fund(db, user, wallet_id, 1_000)

    first = move(client, headers, wallet_id, 400, key="tap")
    second = move(client, headers, wallet_id, 400, key="tap")

    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert balances(db, user) == (400, 600)


def test_a_key_cannot_mean_two_things(client, db, user, headers, wallet_id):
    fund(db, user, wallet_id, 1_000)
    other = client.post(URL, headers=headers, json=RENT).json()["id"]
    move(client, headers, wallet_id, 400, key="tap")

    another_amount = move(client, headers, wallet_id, 401, key="tap")
    another_wallet = move(client, headers, other, 400, key="tap")

    for response in (another_amount, another_wallet):
        assert response.status_code == 409
        assert error_code(response) == "idempotency_key_reused"
    assert balances(db, user) == (400, 600)


def test_two_users_can_use_the_same_key(client, db, headers, wallet_id, user):
    other = create_user(db)
    other_wallet = create_wallet(
        db, other, WalletCreateRequest(**RENT), ClientInfo()
    ).id
    fund(db, user, wallet_id, 100)
    fund(db, other, other_wallet, 100)

    mine = move(client, headers, wallet_id, 100, key="same")
    theirs = move(client, login(client, other), other_wallet, 100, key="same")

    assert mine.status_code == theirs.status_code == 201
    assert mine.json()["id"] != theirs.json()["id"]


def test_the_same_key_at_the_same_moment(db, user, wallet_id, monkeypatch):
    fund(db, user, wallet_id, 1_000)
    # Hold everyone back until each has seen that the key is new.
    barrier = threading.Barrier(4)
    real_find = wallet_service.find_earlier_move
    first_look = threading.local()

    def slow_find(*args):
        earlier = real_find(*args)
        if not hasattr(first_look, "done"):
            first_look.done = True
            barrier.wait(timeout=20)
        return earlier

    monkeypatch.setattr(wallet_service, "find_earlier_move", slow_find)
    results = []

    def tap():
        session = TestingSessionLocal()
        try:
            results.append(
                move_to_salary(
                    session, user, wallet_id, 100, "tap", ClientInfo()
                ).id
            )
        finally:
            session.close()

    threads = [threading.Thread(target=tap) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 4
    assert len(set(results)) == 1
    assert balances(db, user) == (100, 900)
