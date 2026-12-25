"""Split rules: writing them, turning them on, and the summary."""

import threading
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

import app.services.salary as salary_service
from app.core.client import ClientInfo
from app.core.errors import AppError
from app.models.audit_event import AuditEvent
from app.models.destination import Beneficiary, Wallet
from app.models.kyc_verification import KycVerification
from app.models.split_rule import SplitRule
from app.services import split_rule as split_rule_service
from app.services import wallet as wallet_service
from tests.conftest import TestingSessionLocal
from tests.helpers import create_user, login

URL = "/api/v1/split-rules"
WALLETS = "/api/v1/wallets"
BENEFICIARIES = "/api/v1/beneficiaries"
PROFILE = "/api/v1/salary-profile"


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@pytest.fixture
def user(db):
    return create_user(db)


@pytest.fixture
def headers(client, user):
    return login(client, user)


def add_wallet(db, user, name="Rent"):
    wallet = Wallet(
        user_id=user.id, name=name, category="rent", accent_color="green"
    )
    db.add(wallet)
    db.commit()
    return wallet


def add_beneficiary(db, user, name="Mum"):
    beneficiary = Beneficiary(
        user_id=user.id,
        name=name,
        category="family",
        bank_code="057",
        bank_name="Zenith Bank",
        account_number=str(uuid4().int)[:10],
        account_name="FUNKE ADEBAYO",
    )
    db.add(beneficiary)
    db.commit()
    return beneficiary


def body_for(destination, **changes):
    """A 10% rule for this wallet or beneficiary."""
    is_wallet = isinstance(destination, Wallet)
    return {
        "name": f"Rule for {destination.name}",
        "destination_type": "wallet" if is_wallet else "beneficiary",
        "destination_id": str(destination.id),
        "method": "percentage",
        "percentage": "10",
        **changes,
    }


def fixed(amount):
    return {"method": "fixed", "amount": amount, "percentage": None}


def create(client, headers, destination, **changes):
    response = client.post(
        URL, headers=headers, json=body_for(destination, **changes)
    )
    assert response.status_code == 201, response.text
    return response.json()


def act(client, headers, rule, action):
    return client.post(f"{URL}/{rule['id']}/{action}", headers=headers)


def create_active(client, headers, destination, **changes):
    rule = create(client, headers, destination, **changes)
    response = act(client, headers, rule, "activate")
    assert response.status_code == 200, response.text
    return response.json()


def error_code(response):
    return response.json()["error"]["code"]


def saved(db, rule):
    db.rollback()
    return db.get(SplitRule, UUID(rule["id"]))


def actions(db, user):
    db.rollback()
    return db.scalars(
        select(AuditEvent.action)
        .where(
            AuditEvent.user_id == user.id,
            AuditEvent.action.like("split_rule%"),
        )
        .order_by(AuditEvent.created_at)
    ).all()


# --------------------------------------------------
# CREATE
# --------------------------------------------------

def test_rules_need_a_login(client):
    one = f"{URL}/{uuid4()}"

    assert client.get(URL).status_code == 401
    assert client.post(URL, json={}).status_code == 401
    assert client.get(f"{URL}/summary").status_code == 401
    assert client.get(one).status_code == 401
    assert client.patch(one, json={}).status_code == 401
    assert client.delete(one).status_code == 401
    for action in ("activate", "pause", "resume"):
        assert client.post(f"{one}/{action}").status_code == 401


def test_create_for_a_beneficiary(client, db, user, headers):
    mum = add_beneficiary(db, user)

    body = create(
        client,
        headers,
        mum,
        name="  Mother's Monthly Allowance ",
        priority=1,
        **fixed(5_000_000),
    )

    assert body.pop("id")
    assert body.pop("created_at")
    assert body.pop("updated_at")
    assert body == {
        "name": "Mother's Monthly Allowance",
        "status": "draft",
        "destination": {
            "type": "beneficiary",
            "id": str(mum.id),
            "name": "Mum",
            "detail": "Zenith Bank",
        },
        "method": "fixed",
        "amount": 5_000_000,
        "percentage": None,
        "priority": 1,
        "allocated_this_month": 0,
    }


@pytest.mark.parametrize(
    ("sent", "stored", "shown"),
    [
        ("12.5", 1_250, "12.5"),
        (12.5, 1_250, "12.5"),
        ("33.33", 3_333, "33.33"),
        # As a float, 8.29 * 100 is 828.99.
        (8.29, 829, "8.29"),
        ("0.01", 1, "0.01"),
        (10, 1_000, "10"),
        ("100", 10_000, "100"),
        ("12.50", 1_250, "12.5"),
    ],
)
def test_percentages_are_exact(client, db, user, headers, sent, stored, shown):
    rule = create(client, headers, add_wallet(db, user), percentage=sent)

    assert rule["percentage"] == shown
    assert rule["amount"] is None
    assert rule["priority"] == 10
    assert saved(db, rule).percentage_bp == stored


@pytest.mark.parametrize(
    "change",
    [
        {"percentage": "12.345"},
        {"percentage": 0},
        {"percentage": "100.01"},
        {"percentage": -5},
        {"percentage": "NaN"},
        {"percentage": None},
        {"amount": 100},
        {"method": "fixed"},
        {"method": "fixed", "amount": 100},
        {"method": "fixed", "percentage": None},
        fixed(0),
        fixed(1.5),
        fixed(10**12 + 1),
        {"method": "half"},
        {"destination_type": "bank"},
        {"destination_id": "x"},
        {"priority": 0},
        {"priority": 11},
        {"name": "  "},
        {"name": "x" * 81},
    ],
    ids=str,
)
def test_bad_rules_are_refused(client, db, user, headers, change):
    wallet = add_wallet(db, user)

    response = client.post(
        URL, headers=headers, json=body_for(wallet, **change)
    )

    assert response.status_code == 422
    assert error_code(response) == "validation_error"


def test_destination_must_be_mine_and_exist(client, db, user, headers):
    stranger = create_user(db)
    archived = add_wallet(db, user)
    wallet_service.archive_wallet(db, user, archived.id, ClientInfo())
    mine = add_wallet(db, user)

    bodies = [
        body_for(add_wallet(db, stranger)),
        body_for(add_beneficiary(db, stranger)),
        body_for(archived),
        body_for(mine, destination_id=str(uuid4())),
        # A wallet's id is not a beneficiary's id.
        body_for(mine, destination_type="beneficiary"),
    ]

    for body in bodies:
        response = client.post(URL, headers=headers, json=body)
        assert response.status_code == 404
        assert error_code(response) == "destination_not_found"


@pytest.mark.parametrize("add", [add_wallet, add_beneficiary])
def test_one_rule_for_each_destination(client, db, user, headers, add):
    destination = add(db, user)
    first = create(client, headers, destination)

    second = client.post(URL, headers=headers, json=body_for(destination))
    assert second.status_code == 409
    assert error_code(second) == "rule_exists"

    client.delete(f"{URL}/{first['id']}", headers=headers)
    assert create(client, headers, destination)["id"] != first["id"]


# --------------------------------------------------
# KYC
# --------------------------------------------------

def test_drafts_need_no_kyc_but_activating_does(client, db):
    user = create_user(db, verified=False)
    headers = login(client, user)
    rule = create(client, headers, add_wallet(db, user))

    edited = client.patch(
        f"{URL}/{rule['id']}", headers=headers, json={"name": "New"}
    )
    refused = act(client, headers, rule, "activate")

    assert edited.status_code == 200
    assert refused.status_code == 403
    assert error_code(refused) == "kyc_required"
    # Nothing the user typed is lost.
    still_there = client.get(f"{URL}/{rule['id']}", headers=headers).json()
    assert (still_there["name"], still_there["status"]) == ("New", "draft")
    assert client.delete(
        f"{URL}/{rule['id']}", headers=headers
    ).status_code == 204


def test_resuming_needs_kyc_but_pausing_does_not(client, db, user, headers):
    rule = create_active(client, headers, add_wallet(db, user))
    db.scalar(
        select(KycVerification).where(KycVerification.user_id == user.id)
    ).status = "reverification_required"
    db.commit()

    assert act(client, headers, rule, "pause").status_code == 200
    assert act(client, headers, rule, "resume").status_code == 403


# --------------------------------------------------
# STATUSES
# --------------------------------------------------

def test_the_life_of_a_rule(client, db, user, headers):
    rule = create(client, headers, add_wallet(db, user))

    steps = [
        ("activate", "active"),
        ("pause", "paused"),
        ("resume", "active"),
    ]
    for action, status in steps:
        # The second tap changes nothing, and isn't noted twice.
        for _ in range(2):
            response = act(client, headers, rule, action)
            assert response.status_code == 200
            assert response.json()["status"] == status

    assert saved(db, rule).activated_at is not None
    client.patch(f"{URL}/{rule['id']}", headers=headers, json={"priority": 2})
    client.delete(f"{URL}/{rule['id']}", headers=headers)

    assert sorted(actions(db, user)) == sorted(
        [
            "split_rule_created",
            "split_rule_activated",
            "split_rule_paused",
            "split_rule_resumed",
            "split_rule_updated",
            "split_rule_deleted",
        ]
    )


@pytest.mark.parametrize(
    ("before", "action"),
    [([], "pause"), ([], "resume"), (["activate", "pause"], "activate")],
)
def test_actions_that_make_no_sense(client, db, user, headers, before, action):
    rule = create(client, headers, add_wallet(db, user))
    for step in before:
        act(client, headers, rule, step)

    response = act(client, headers, rule, action)

    assert response.status_code == 409
    assert error_code(response) == "invalid_rule_status"


def test_deleted_rules_are_hidden_but_kept(client, db, user, headers):
    rule = create(client, headers, add_wallet(db, user))
    url = f"{URL}/{rule['id']}"

    assert client.delete(url, headers=headers).status_code == 204

    assert client.get(url, headers=headers).status_code == 404
    assert client.delete(url, headers=headers).status_code == 404
    assert act(client, headers, rule, "activate").status_code == 404
    assert client.get(URL, headers=headers).json()["total"] == 0
    assert saved(db, rule).deleted_at is not None


def test_other_peoples_rules_do_not_exist(client, db, user, headers):
    rule = create(client, headers, add_wallet(db, user))
    stranger = login(client, create_user(db))
    url = f"{URL}/{rule['id']}"

    responses = [
        client.get(url, headers=stranger),
        client.patch(url, headers=stranger, json={"name": "Mine"}),
        client.delete(url, headers=stranger),
        *(
            act(client, stranger, rule, action)
            for action in ("activate", "pause", "resume")
        ),
    ]

    assert [r.status_code for r in responses] == [404] * 6
    assert client.get(URL, headers=stranger).json()["items"] == []
    assert client.get(url, headers=headers).json() == rule


# --------------------------------------------------
# NEVER MORE THAN 100%
# --------------------------------------------------

def test_active_percentages_stop_at_100(client, db, user, headers):
    first = create_active(
        client, headers, add_wallet(db, user), percentage="60"
    )
    second = create(client, headers, add_wallet(db, user), percentage="50")

    refused = act(client, headers, second, "activate")
    assert refused.status_code == 409
    assert error_code(refused) == "over_allocated"
    assert saved(db, second).status == "draft"

    # A paused rule doesn't count.
    act(client, headers, first, "pause")
    assert act(client, headers, second, "activate").status_code == 200

    # But it can't come back while the other one is active.
    back = act(client, headers, first, "resume")
    assert error_code(back) == "over_allocated"


def test_exactly_100_is_fine(client, db, user, headers):
    create_active(client, headers, add_wallet(db, user), percentage="99.99")

    create_active(client, headers, add_wallet(db, user), percentage="0.01")


def test_fixed_amounts_and_other_users_do_not_count(client, db, user, headers):
    stranger = create_user(db)
    create_active(
        client,
        login(client, stranger),
        add_wallet(db, stranger),
        percentage="100",
    )
    create_active(client, headers, add_wallet(db, user), **fixed(10**12))

    create_active(client, headers, add_wallet(db, user), percentage="100")


def test_editing_an_active_rule_checks_the_total(client, db, user, headers):
    create_active(client, headers, add_wallet(db, user), percentage="60")
    rule = create_active(
        client, headers, add_wallet(db, user), percentage="40"
    )
    url = f"{URL}/{rule['id']}"
    too_much = {"method": "percentage", "percentage": "41"}

    refused = client.patch(url, headers=headers, json=too_much)
    assert refused.status_code == 409
    assert error_code(refused) == "over_allocated"
    assert client.get(url, headers=headers).json()["percentage"] == "40"

    # While it's paused, the user can write what they like.
    act(client, headers, rule, "pause")
    assert client.patch(url, headers=headers, json=too_much).status_code == 200


def test_two_activations_at_once(client, db, user, headers, monkeypatch):
    rules = [
        create(client, headers, add_wallet(db, user), percentage=percentage)
        for percentage in ("60", "50")
    ]
    # Hold each one after its check. Without the lock, both would have
    # passed the check by now.
    meet = threading.Barrier(2)
    real_check = split_rule_service.check_total_percentage

    def slow_check(*args):
        real_check(*args)
        try:
            meet.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass

    monkeypatch.setattr(
        split_rule_service, "check_total_percentage", slow_check
    )
    results = []

    def activate(rule):
        session = TestingSessionLocal()
        try:
            split_rule_service.activate_rule(
                session, user, UUID(rule["id"]), ClientInfo()
            )
            results.append("active")
        except AppError as exc:
            results.append(exc.code)
        finally:
            session.close()

    threads = [
        threading.Thread(target=activate, args=(rule,)) for rule in rules
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert sorted(results) == ["active", "over_allocated"]


# --------------------------------------------------
# EDIT
# --------------------------------------------------

def test_edit(client, db, user, headers):
    rule = create(client, headers, add_wallet(db, user), priority=3)
    url = f"{URL}/{rule['id']}"

    to_fixed = client.patch(
        url, headers=headers, json={"method": "fixed", "amount": 700}
    ).json()
    renamed = client.patch(url, headers=headers, json={"name": "New"}).json()

    assert (to_fixed["amount"], to_fixed["percentage"]) == (700, None)
    assert to_fixed["name"] == rule["name"]
    assert (renamed["name"], renamed["amount"]) == ("New", 700)
    assert renamed["priority"] == 3
    assert renamed["destination"] == rule["destination"]


@pytest.mark.parametrize(
    "body",
    [
        {"name": None},
        {"method": None},
        {"priority": None},
        {"amount": 100},
        {"percentage": "5"},
        {"method": "fixed"},
        {"method": "fixed", "percentage": "5"},
        {"method": "percentage", "percentage": "12.345"},
    ],
    ids=str,
)
def test_bad_edits_are_refused(client, db, user, headers, body):
    rule = create(client, headers, add_wallet(db, user))
    url = f"{URL}/{rule['id']}"

    assert client.patch(url, headers=headers, json=body).status_code == 422
    assert client.get(url, headers=headers).json() == rule


def test_the_destination_cannot_change(client, db, user, headers):
    rule = create(client, headers, add_wallet(db, user))
    other = add_wallet(db, user, "Other")

    response = client.patch(
        f"{URL}/{rule['id']}",
        headers=headers,
        json={"destination_id": str(other.id), "name": "New"},
    )

    assert response.json()["destination"] == rule["destination"]


# --------------------------------------------------
# LIST AND SUMMARY
# --------------------------------------------------

def test_list_order_filter_and_search(client, db, user, headers):
    late = create(client, headers, add_wallet(db, user, "Late"), priority=9)
    old = create(client, headers, add_wallet(db, user, "Old"), priority=2)
    new = create(client, headers, add_beneficiary(db, user), priority=2)
    act(client, headers, new, "activate")

    def ids(**params):
        response = client.get(URL, headers=headers, params=params)
        assert response.status_code == 200
        assert response.json()["total"] == len(response.json()["items"])
        return [rule["id"] for rule in response.json()["items"]]

    assert ids() == [old["id"], new["id"], late["id"]]
    assert ids(status="active") == [new["id"]]
    assert ids(status="draft") == [old["id"], late["id"]]
    assert ids(status="paused") == []
    assert ids(q="MUM") == [new["id"]]
    assert ids(q="%") == []
    assert client.get(
        f"{URL}?status=deleted", headers=headers
    ).status_code == 422


def test_pages(client, db, user, headers):
    for number in range(21):
        create(client, headers, add_wallet(db, user, f"W{number}"))

    first = client.get(URL, headers=headers).json()
    second = client.get(f"{URL}?page=2", headers=headers).json()

    assert (first["total"], len(first["items"])) == (21, 20)
    assert (second["total"], len(second["items"])) == (21, 1)
    ids = {rule["id"] for rule in first["items"] + second["items"]}
    assert len(ids) == 21


def set_salary(client, headers, monthly_salary, payday=28):
    response = client.put(
        PROFILE,
        headers=headers,
        json={"payday": payday, "monthly_salary": monthly_salary},
    )
    assert response.status_code == 200


def test_summary(client, db, user, headers):
    set_salary(client, headers, 85_000_000)
    second = create_active(
        client, headers, add_wallet(db, user), **fixed(52_750_000)
    )
    first = create_active(
        client, headers, add_wallet(db, user), percentage="10", priority=1
    )
    paused = create_active(client, headers, add_wallet(db, user))
    act(client, headers, paused, "pause")
    create(client, headers, add_wallet(db, user))

    # These are the numbers in the Figma.
    assert client.get(f"{URL}/summary", headers=headers).json() == {
        "monthly_salary": 85_000_000,
        "total_allocated": 61_250_000,
        "allocated_percent": 72,
        "remaining": 23_750_000,
        "segments": [
            {
                "rule_id": first["id"],
                "name": first["name"],
                "amount": 8_500_000,
            },
            {
                "rule_id": second["id"],
                "name": second["name"],
                "amount": 52_750_000,
            },
        ],
        "warnings": [],
    }


def test_summary_warns_when_rules_pass_the_salary(client, db, user, headers):
    set_salary(client, headers, 1_000)
    create_active(client, headers, add_wallet(db, user), **fixed(1_500))

    summary = client.get(f"{URL}/summary", headers=headers).json()

    assert summary["remaining"] == 0
    assert summary["allocated_percent"] == 150
    assert summary["warnings"] == ["exceeds_salary"]


@pytest.mark.parametrize("has_profile", [False, True])
def test_summary_without_a_salary(client, db, user, headers, has_profile):
    if has_profile:
        set_salary(client, headers, None)
    create_active(client, headers, add_wallet(db, user))

    assert client.get(f"{URL}/summary", headers=headers).json() == {
        "monthly_salary": None,
        "total_allocated": None,
        "allocated_percent": None,
        "remaining": None,
        "segments": [],
        "warnings": [],
    }


# --------------------------------------------------
# WALLETS AND BENEFICIARIES KNOW THEIR RULE
# --------------------------------------------------

@pytest.mark.parametrize(
    ("add", "url"),
    [(add_wallet, WALLETS), (add_beneficiary, BENEFICIARIES)],
)
def test_a_destination_with_a_rule(client, db, user, headers, add, url):
    destination = add(db, user)
    url = f"{url}/{destination.id}"
    assert client.get(url, headers=headers).json()["rule"] is None

    rule = create(client, headers, destination)

    assert client.get(url, headers=headers).json()["rule"] == {
        "id": rule["id"],
        "name": rule["name"],
        "status": "draft",
        "method": "percentage",
        "amount": None,
        "percentage": "10",
        "priority": 10,
    }

    # A rule must never quietly start pointing somewhere else.
    refused = client.delete(url, headers=headers)
    assert refused.status_code == 409
    assert error_code(refused) == "has_split_rule"

    client.delete(f"{URL}/{rule['id']}", headers=headers)
    assert client.get(url, headers=headers).json()["rule"] is None
    assert client.delete(url, headers=headers).status_code == 204


def test_next_split_date_and_rule_filter(
    client, db, user, headers, monkeypatch
):
    monkeypatch.setattr(
        salary_service, "lagos_today", lambda: date(2026, 12, 22)
    )
    set_salary(client, headers, 1_000)
    mum = add_beneficiary(db, user, "Mum")
    dad = add_beneficiary(db, user, "Dad")
    add_beneficiary(db, user, "Friend")
    create_active(client, headers, mum)
    act(client, headers, create_active(client, headers, dad), "pause")

    def dates(**params):
        body = client.get(BENEFICIARIES, headers=headers, params=params).json()
        assert body["total"] == len(body["items"])
        return {b["name"]: b["next_split_date"] for b in body["items"]}

    assert dates() == {"Mum": "2026-12-28", "Dad": None, "Friend": None}
    assert dates(rule_status="active") == {"Mum": "2026-12-28"}
    assert dates(rule_status="paused") == {"Dad": None}


def test_a_wallet_cannot_vanish_while_its_rule_is_saved(
    db, user, monkeypatch
):
    """Deleting waits for the rule, then refuses."""
    wallet = add_wallet(db, user)
    results = []

    def delete():
        with TestingSessionLocal() as session:
            try:
                wallet_service.archive_wallet(
                    session, user, wallet.id, ClientInfo()
                )
                results.append("deleted")
            except AppError as exc:
                results.append(exc.code)

    thread = threading.Thread(target=delete)
    with TestingSessionLocal() as session:
        split_rule_service.find_destination(session, user, "wallet", wallet.id)
        thread.start()
        thread.join(timeout=1)
        assert thread.is_alive()
        session.add(
            SplitRule(
                user_id=user.id,
                name="Rent",
                destination_type="wallet",
                wallet_id=wallet.id,
                method="fixed",
                amount=100,
                priority=10,
            )
        )
        session.commit()
    thread.join(timeout=20)

    assert results == ["has_split_rule"]


# --------------------------------------------------
# THE DATABASE REFUSES BROKEN RULES TOO
# --------------------------------------------------

@pytest.mark.parametrize(
    "change",
    [
        {"wallet_id": None},
        {"destination_type": "beneficiary"},
        {"destination_type": "bank"},
        {"amount": None},
        {"amount": 0},
        {"percentage_bp": 100},
        {"method": "percentage"},
        {"method": "percentage", "amount": None},
        {"method": "percentage", "amount": None, "percentage_bp": 10_001},
        {"method": "percentage", "amount": None, "percentage_bp": 0},
        {"priority": 0},
        {"priority": 11},
        {"status": "on"},
    ],
    ids=str,
)
def test_database_checks(db, user, change):
    good = {
        "user_id": user.id,
        "name": "Rent",
        "destination_type": "wallet",
        "wallet_id": add_wallet(db, user).id,
        "method": "fixed",
        "amount": 100,
        "priority": 1,
    }
    db.add(SplitRule(**good, status="draft"))
    db.flush()
    db.rollback()

    db.add(SplitRule(**{**good, "status": "draft", **change}))
    with pytest.raises(IntegrityError):
        db.flush()

    db.rollback()
    assert db.scalar(
        select(func.count())
        .select_from(SplitRule)
        .where(SplitRule.user_id == user.id)
    ) == 0
