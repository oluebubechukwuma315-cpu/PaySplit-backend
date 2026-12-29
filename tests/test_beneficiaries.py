"""Beneficiaries: bank list, account lookup and saved accounts."""

import logging
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

import app.services.beneficiary as beneficiary_service
from app.core.client import ClientInfo
from app.core.limiter import limiter
from app.integrations.payments.fake import (
    UNKNOWN_ACCOUNT,
    FakePaymentProvider,
)
from app.models.audit_event import AuditEvent
from app.models.destination import Beneficiary
from app.models.salary import CollectionAccount
from app.models.transaction import Transaction
from app.schemas.beneficiary import BeneficiaryUpdateRequest
from app.services.ledger import new_reference
from tests.conftest import TestingSessionLocal
from tests.helpers import create_user, login

URL = "/api/v1/beneficiaries"
NUMBER = "0123454857"
MUM = {"bank_code": "057", "account_number": NUMBER, "category": "family"}


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@pytest.fixture(autouse=True)
def provider(monkeypatch):
    fake = FakePaymentProvider()
    monkeypatch.setattr(
        beneficiary_service, "get_payment_provider", lambda: fake
    )
    return fake


@pytest.fixture
def user(db):
    # Not verified: none of this moves money.
    return create_user(db, verified=False)


@pytest.fixture
def headers(client, user):
    return login(client, user)


@pytest.fixture
def mum(client, headers):
    response = client.post(URL, headers=headers, json=MUM)
    assert response.status_code == 201
    return response.json()


def saved(db, beneficiary):
    db.rollback()
    return db.get(Beneficiary, UUID(beneficiary["id"]))


def give_recipient_code(db, beneficiary):
    saved(db, beneficiary).provider_recipient_code = "RCP_old"
    db.commit()


def error_code(response):
    return response.json()["error"]["code"]


# --------------------------------------------------
# BANKS AND LOOKUP
# --------------------------------------------------

def test_beneficiaries_need_a_login(client):
    url = f"{URL}/{uuid4()}"

    assert client.get("/api/v1/banks").status_code == 401
    assert client.post(f"{URL}/lookup", json=MUM).status_code == 401
    assert client.post(URL, json=MUM).status_code == 401
    assert client.get(URL).status_code == 401
    assert client.get(url).status_code == 401
    assert client.patch(url, json={}).status_code == 401
    assert client.delete(url).status_code == 401


def test_banks(client, headers):
    response = client.get("/api/v1/banks", headers=headers)

    assert response.status_code == 200
    assert {"code": "057", "name": "Zenith Bank"} in response.json()


def test_lookup(client, headers):
    response = client.post(
        f"{URL}/lookup",
        headers=headers,
        json={"bank_code": "057", "account_number": NUMBER},
    )

    assert response.status_code == 200
    assert response.json() == {"account_name": "TEST PERSON 4857"}


@pytest.mark.parametrize("path", [f"{URL}/lookup", URL])
@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"account_number": UNKNOWN_ACCOUNT}, "account_not_found"),
        ({"bank_code": "999"}, "unknown_bank"),
        ({"account_number": "123"}, "validation_error"),
        ({"account_number": "01234548570"}, "validation_error"),
        ({"account_number": "01234 4857"}, "validation_error"),
        ({"account_number": "٠١٢٣٤٥٦٧٨٩"}, "validation_error"),
        ({"account_number": 1234567890}, "validation_error"),
    ],
    ids=str,
)
def test_bad_accounts_are_refused(client, headers, path, change, code):
    response = client.post(path, headers=headers, json={**MUM, **change})

    assert response.status_code == 422
    assert error_code(response) == code


@pytest.mark.parametrize("problem", ["down", "rejects"])
def test_paystack_problems_give_503(client, db, user, headers, provider, problem):
    setattr(provider, problem, True)

    assert client.post(URL, headers=headers, json=MUM).status_code == 503
    assert client.post(
        f"{URL}/lookup", headers=headers, json=MUM
    ).status_code == 503

    provider.down = True
    assert client.get("/api/v1/banks", headers=headers).status_code == 503
    assert client.get(URL, headers=headers).json()["total"] == 0


def test_lookups_are_limited_for_each_user(client, db, headers, provider):
    limiter.reset()
    body = {"bank_code": "057", "account_number": NUMBER}
    statuses = [
        client.post(f"{URL}/lookup", headers=headers, json=body).status_code
        for _ in range(31)
    ]

    assert statuses == [200] * 30 + [429]
    # Saving looks the account up too, so it counts.
    refused = client.post(URL, headers=headers, json=MUM)
    assert refused.status_code == 429
    assert error_code(refused) == "rate_limited"
    assert provider.calls.count("resolve_account") == 30

    # Same IP address, another user.
    stranger = login(client, create_user(db))
    assert client.post(
        f"{URL}/lookup", headers=stranger, json=body
    ).status_code == 200


# --------------------------------------------------
# CREATE
# --------------------------------------------------

def test_create(client, db, user, headers):
    response = client.post(
        URL,
        headers=headers,
        json={**MUM, "name": " Mum ", "narration": "Monthly allowance"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body.pop("id")
    assert body.pop("created_at")
    assert body == {
        "name": "Mum",
        "category": "family",
        "bank_code": "057",
        "bank_name": "Zenith Bank",
        "account_name": "TEST PERSON 4857",
        "account_number": NUMBER,
        "account_number_masked": "******4857",
        "narration": "Monthly allowance",
        "next_split_date": None,
        "rule": None,
    }
    assert db.scalar(
        select(func.count()).select_from(AuditEvent).where(
            AuditEvent.user_id == user.id,
            AuditEvent.action == "beneficiary_added",
        )
    ) == 1


def test_the_banks_names_are_used_not_the_apps(client, headers):
    response = client.post(
        URL,
        headers=headers,
        json={**MUM, "account_name": "FAKE NAME", "bank_name": "Fake Bank"},
    )

    assert response.json()["account_name"] == "TEST PERSON 4857"
    assert response.json()["bank_name"] == "Zenith Bank"


@pytest.mark.parametrize("name", [None, "", "  "])
def test_without_a_name_the_account_name_is_used(client, headers, name):
    response = client.post(URL, headers=headers, json={**MUM, "name": name})

    assert response.json()["name"] == "TEST PERSON 4857"


def test_my_own_salary_account_is_refused(client, db, user, headers):
    db.add(
        CollectionAccount(
            user_id=user.id, status="active", account_number="9912345678"
        )
    )
    db.commit()

    response = client.post(
        URL, headers=headers, json={**MUM, "account_number": "9912345678"}
    )

    assert response.status_code == 422
    assert error_code(response) == "own_account"


def test_no_duplicates(client, db, headers, mum):
    again = client.post(URL, headers=headers, json=MUM)
    other_bank = client.post(
        URL, headers=headers, json={**MUM, "bank_code": "058"}
    )
    other_user = client.post(
        URL, headers=login(client, create_user(db)), json=MUM
    )

    assert again.status_code == 409
    assert error_code(again) == "beneficiary_exists"
    assert other_bank.status_code == other_user.status_code == 201


# --------------------------------------------------
# READ
# --------------------------------------------------

def test_the_list_hides_the_account_number(client, headers, mum):
    response = client.get(URL, headers=headers)

    assert response.json()["items"][0]["account_number_masked"] == "******4857"
    assert NUMBER not in response.text


def test_the_account_number_is_not_logged(client, headers, caplog, provider):
    with caplog.at_level(logging.DEBUG, logger="app"):
        client.post(URL, headers=headers, json=MUM)
        provider.down = True
        client.post(f"{URL}/lookup", headers=headers, json=MUM)

    assert NUMBER not in caplog.text


def test_pages_and_search(client, headers):
    people = [(NUMBER, "100% Mum_")] + [
        (f"55555500{n:02d}", f"Friend {n:02d}") for n in range(1, 21)
    ]
    for number, name in people:
        body = {**MUM, "account_number": number, "name": name}
        assert client.post(URL, headers=headers, json=body).status_code == 201

    first = client.get(URL, headers=headers).json()
    second = client.get(f"{URL}?page=2", headers=headers).json()

    assert (first["total"], first["page_size"]) == (21, 20)
    ids = {item["id"] for item in first["items"] + second["items"]}
    assert len(ids) == 21
    assert first["items"][0]["name"] == "Friend 20"

    def search(q):
        return client.get(URL, headers=headers, params={"q": q}).json()["total"]

    assert search("friend 1") == 10
    assert search("ZENITH") == 21
    assert search("4857") == 1
    assert search("nobody") == 0
    # % and _ are ordinary characters, not wildcards.
    assert search("%") == 1
    assert search("_") == 1


def test_bad_pages_are_refused(client, headers):
    for query in ("page=0", "page=x", "q=" + "x" * 101, "q=%00"):
        assert client.get(f"{URL}?{query}", headers=headers).status_code == 422


def test_other_peoples_beneficiaries_do_not_exist(client, db, headers, mum):
    stranger = login(client, create_user(db))
    url = f"{URL}/{mum['id']}"

    responses = [
        client.get(url, headers=stranger),
        client.patch(url, headers=stranger, json={"name": "Mine"}),
        client.delete(url, headers=stranger),
    ]

    assert [r.status_code for r in responses] == [404] * 3
    assert client.get(URL, headers=stranger).json()["items"] == []
    assert client.get(url, headers=headers).json() == mum


# --------------------------------------------------
# EDIT
# --------------------------------------------------

def test_a_new_account_is_checked_and_clears_the_recipient(
    client, db, headers, mum
):
    give_recipient_code(db, mum)

    response = client.patch(
        f"{URL}/{mum['id']}",
        headers=headers,
        json={"account_number": "1111112222"},
    )

    assert response.status_code == 200
    assert response.json()["account_name"] == "TEST PERSON 2222"
    # Nobody chose a name, so it follows the account.
    assert response.json()["name"] == "TEST PERSON 2222"
    assert saved(db, mum).provider_recipient_code is None


def test_a_new_bank_also_clears_the_recipient(client, db, headers, mum):
    give_recipient_code(db, mum)

    response = client.patch(
        f"{URL}/{mum['id']}", headers=headers, json={"bank_code": "058"}
    )

    assert response.json()["bank_name"] == "Guaranty Trust Bank"
    assert saved(db, mum).provider_recipient_code is None


def test_other_edits_keep_the_recipient(client, db, headers, mum, provider):
    give_recipient_code(db, mum)
    lookups = provider.calls.count("resolve_account")

    response = client.patch(
        f"{URL}/{mum['id']}",
        headers=headers,
        json={"name": "Mum", "account_number": NUMBER, "category": "rent"},
    )

    assert response.json()["name"] == "Mum"
    assert response.json()["category"] == "rent"
    assert saved(db, mum).provider_recipient_code == "RCP_old"
    assert provider.calls.count("resolve_account") == lookups


def test_a_chosen_name_stays(client, headers, mum):
    url = f"{URL}/{mum['id']}"
    client.patch(url, headers=headers, json={"name": "Mum"})

    changed = client.patch(
        url, headers=headers, json={"account_number": "1111112222"}
    )
    cleared = client.patch(url, headers=headers, json={"name": None})

    assert changed.json()["name"] == "Mum"
    assert cleared.json()["name"] == "TEST PERSON 2222"


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"account_number": UNKNOWN_ACCOUNT}, 422, "account_not_found"),
        ({"bank_code": "999"}, 422, "unknown_bank"),
        ({"bank_code": None}, 422, "validation_error"),
        ({"category": None}, 422, "validation_error"),
        ({"account_number": "2222222222"}, 409, "beneficiary_exists"),
    ],
    ids=str,
)
def test_refused_edits_change_nothing(client, headers, mum, body, status, code):
    client.post(
        URL, headers=headers, json={**MUM, "account_number": "2222222222"}
    )

    response = client.patch(f"{URL}/{mum['id']}", headers=headers, json=body)

    assert response.status_code == status
    assert error_code(response) == code
    assert client.get(f"{URL}/{mum['id']}", headers=headers).json() == mum


def test_two_edits_at_once_never_mix_accounts(db, user, mum, provider):
    """One edit changes the number while the other waits for the bank."""
    real_resolve = provider.resolve_account

    def edit(session, **changes):
        beneficiary_service.update_beneficiary(
            session,
            user,
            UUID(mum["id"]),
            BeneficiaryUpdateRequest(**changes),
            ClientInfo(),
        )

    def resolve_with_an_edit_in_between(number, bank_code):
        provider.resolve_account = real_resolve
        with TestingSessionLocal() as session:
            edit(session, account_number="1111112222", name="Dad")
        return real_resolve(number, bank_code)

    provider.resolve_account = resolve_with_an_edit_in_between
    with TestingSessionLocal() as session:
        edit(session, bank_code="058")

    row = saved(db, mum)
    assert (row.bank_code, row.account_number, row.account_name) == (
        "058",
        NUMBER,
        "TEST PERSON 4857",
    )
    assert row.name == "Dad"


# --------------------------------------------------
# DELETE
# --------------------------------------------------

def test_delete_then_add_again(client, db, headers, mum):
    url = f"{URL}/{mum['id']}"

    assert client.delete(url, headers=headers).status_code == 204
    assert client.get(url, headers=headers).status_code == 404
    assert client.get(URL, headers=headers).json()["total"] == 0
    assert saved(db, mum).archived_at is not None

    again = client.post(URL, headers=headers, json=MUM)
    assert again.status_code == 201
    assert again.json()["id"] != mum["id"]


@pytest.mark.parametrize(
    ("status", "answer"),
    [("pending", 409), ("retrying", 409), ("success", 204), ("failed", 204)],
)
def test_not_deleted_while_money_is_on_its_way(
    client, db, user, headers, mum, status, answer
):
    transaction = Transaction(
        user_id=user.id,
        reference=new_reference(),
        type="beneficiary_transfer",
        status=status,
        amount=100,
        beneficiary_id=UUID(mum["id"]),
    )
    db.add(transaction)
    db.commit()

    response = client.delete(f"{URL}/{mum['id']}", headers=headers)

    assert response.status_code == answer
    if answer == 409:
        assert error_code(response) == "transfer_in_progress"
