"""Salary account: collection account, payday settings and pay-ins."""

import json
import threading
import time
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select

import app.services.collection_account as collection_account_service
import app.services.dev as dev_service
import app.services.salary as salary_service
from app.core.clock import LAGOS
from app.core.config import settings
from app.integrations.payments.fake import FakePaymentProvider
from app.models.audit_event import AuditEvent
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerJournal
from app.models.salary import CollectionAccount, SalaryProfile
from app.models.transaction import Transaction
from app.services.ledger import check_ledger, get_user_balances
from app.services.payday import expected_salary, payday_in
from app.services.salary import record_salary
from tests.conftest import TestingSessionLocal
from tests.salary_helpers import (
    API_KEY,
    WEBHOOK_SECRET,
    WEBHOOK_URL,
    create_user,
    login,
    new_header,
    old_header,
    webhook_body,
)

ACCOUNT_URL = "/api/v1/collection-account"
PROFILE_URL = "/api/v1/salary-profile"
PAY_IN_URL = "/api/v1/dev/pay-in"

SALARY = 85_000_000


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@pytest.fixture(autouse=True)
def provider(monkeypatch):
    fake = FakePaymentProvider()

    for module in (
        collection_account_service,
        salary_service,
        dev_service,
    ):
        monkeypatch.setattr(module, "get_payment_provider", lambda: fake)

    monkeypatch.setattr(settings, "paystack_secret_key", API_KEY)
    monkeypatch.setattr(settings, "paystack_webhook_secret", "")

    return fake


@pytest.fixture(autouse=True)
def ledger_stays_healthy(db):
    yield
    db.rollback()
    assert check_ledger(db) == []


@pytest.fixture
def user(db):
    return create_user(db)


@pytest.fixture
def account(db, user, provider):
    """A verified user's working salary account."""
    collection_account_service.create_collection_account(db, user)
    return db.scalar(
        select(CollectionAccount).where(CollectionAccount.user_id == user.id)
    )


def pay_in(provider, account, amount=SALARY, **changes):
    return provider.receive_payment(
        account.account_number,
        account.provider_customer_code,
        amount,
        **changes,
    )


def send_webhook(client, reference, **data):
    body = webhook_body(reference, **data)
    return client.post(WEBHOOK_URL, content=body, headers=old_header(body))


def salary_balance(db, user):
    db.rollback()
    return get_user_balances(db, user).salary


def salary_rows(db, user):
    db.rollback()
    return db.scalars(
        select(Transaction).where(
            Transaction.user_id == user.id,
            Transaction.type == "salary_in",
        )
    ).all()


def entries(db, transaction):
    """What the ledger holds for this transaction, in a fixed order."""
    rows = db.execute(
        select(LedgerAccount.kind, LedgerEntry.direction, LedgerEntry.amount)
        .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
        .join(LedgerJournal, LedgerJournal.id == LedgerEntry.journal_id)
        .where(LedgerJournal.transaction_id == transaction.id)
        .order_by(LedgerAccount.kind, LedgerEntry.direction)
    )
    return [tuple(row) for row in rows]


def audit_count(db, user, action):
    return db.scalar(
        select(func.count()).select_from(AuditEvent).where(
            AuditEvent.user_id == user.id,
            AuditEvent.action == action,
        )
    )


# --------------------------------------------------
# COLLECTION ACCOUNT
# --------------------------------------------------

def test_account_needs_kyc(client, db, provider):
    headers = login(client, create_user(db, verified=False))

    response = client.post(ACCOUNT_URL, headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "kyc_required"
    assert provider.calls == []


def test_reading_before_there_is_an_account(client, db):
    headers = login(client, create_user(db, verified=False))

    response = client.get(ACCOUNT_URL, headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "status": "not_created",
        "account_number": None,
        "account_name": None,
        "bank_name": None,
    }


def test_salary_endpoints_need_a_login(client):
    assert client.post(ACCOUNT_URL).status_code == 401
    assert client.get(ACCOUNT_URL).status_code == 401
    assert client.put(PROFILE_URL, json={"payday": 1}).status_code == 401
    assert client.get(PROFILE_URL).status_code == 401
    assert client.post(PAY_IN_URL, json={"amount": 1}).status_code == 401


def test_creating_twice_gives_the_same_account(client, db, user, provider):
    headers = login(client, user)

    first = client.post(ACCOUNT_URL, headers=headers)
    second = client.post(ACCOUNT_URL, headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == "active"
    assert first.json()["bank_name"] == "Test Bank"
    assert second.json() == first.json()
    assert client.get(ACCOUNT_URL, headers=headers).json() == first.json()
    assert provider.calls.count("create_customer") == 1
    assert provider.calls.count("create_account") == 1
    assert audit_count(db, user, "collection_account_created") == 1


@pytest.mark.parametrize("lost", ["create_customer", "create_account"])
def test_a_lost_answer_can_be_retried(client, db, user, provider, lost):
    headers = login(client, user)
    provider.lost_answers = {lost}

    first = client.post(ACCOUNT_URL, headers=headers)

    assert first.status_code == 503
    assert first.json()["error"]["code"] == "payment_provider_unavailable"
    assert client.get(ACCOUNT_URL, headers=headers).json()["status"] == (
        "pending"
    )

    provider.lost_answers = set()
    second = client.post(ACCOUNT_URL, headers=headers)

    assert second.status_code == 200
    assert second.json()["status"] == "active"
    assert provider.calls.count("create_account") == 1


def test_a_retry_keeps_the_customer(client, db, user, provider):
    headers = login(client, user)
    provider.lost_answers = {"create_account"}
    client.post(ACCOUNT_URL, headers=headers)

    provider.lost_answers = set()
    client.post(ACCOUNT_URL, headers=headers)

    assert provider.calls.count("create_customer") == 1
    assert len(provider.accounts) == 1


def test_a_refusal_is_saved_and_can_be_retried(client, db, user, provider):
    headers = login(client, user)
    provider.rejects = True

    refused = client.post(ACCOUNT_URL, headers=headers)

    assert refused.status_code == 200
    assert refused.json()["status"] == "failed"
    assert refused.json()["account_number"] is None
    assert audit_count(db, user, "collection_account_failed") == 1

    provider.rejects = False
    assert client.post(ACCOUNT_URL, headers=headers).json()["status"] == (
        "active"
    )


@pytest.mark.parametrize("already_pending", [False, True])
def test_two_taps_at_once_make_one_account(
    db, user, provider, already_pending
):
    if already_pending:
        db.add(CollectionAccount(user_id=user.id))
        db.commit()

    real_create_account = provider.create_account
    numbers = []

    def slow_create_account(customer_code):
        time.sleep(0.2)
        return real_create_account(customer_code)

    provider.create_account = slow_create_account

    def tap():
        session = TestingSessionLocal()
        try:
            numbers.append(
                collection_account_service.create_collection_account(
                    session, user
                ).account_number
            )
        finally:
            session.close()

    threads = [threading.Thread(target=tap) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(numbers) == 5
    assert len(set(numbers)) == 1
    assert provider.calls.count("create_customer") == 1
    assert provider.calls.count("create_account") == 1


# --------------------------------------------------
# SALARY PROFILE
# --------------------------------------------------

def set_today(monkeypatch, today):
    monkeypatch.setattr(salary_service, "lagos_today", lambda: today)


def test_profile_before_it_is_set(client, user):
    response = client.get(PROFILE_URL, headers=login(client, user))

    assert response.status_code == 200
    assert response.json() == {
        "employer": None,
        "monthly_salary": None,
        "payday": None,
        "next_expected_date": None,
        "salary_status": "not_set",
    }


def test_saving_a_profile(client, db, user, monkeypatch):
    set_today(monkeypatch, date(2026, 12, 22))
    headers = login(client, user)

    response = client.put(
        PROFILE_URL,
        headers=headers,
        json={
            "employer": "  Talent Nation ",
            "monthly_salary": SALARY,
            "payday": 28,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "employer": "Talent Nation",
        "monthly_salary": SALARY,
        "payday": 28,
        "next_expected_date": "2026-12-28",
        "salary_status": "expected",
    }
    assert client.get(PROFILE_URL, headers=headers).json() == response.json()
    assert audit_count(db, user, "salary_profile_updated") == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"payday": 0},
        {"payday": 32},
        {"payday": 28, "monthly_salary": 0},
        {"payday": 28, "monthly_salary": 100.5},
        {"payday": 28, "employer": "x" * 121},
    ],
)
def test_bad_profiles_are_refused(client, user, body):
    response = client.put(
        PROFILE_URL, headers=login(client, user), json=body
    )

    assert response.status_code == 422


def test_late_salary_shows_as_awaited(client, db, user, monkeypatch):
    headers = login(client, user)
    set_today(monkeypatch, date(2026, 11, 1))
    client.put(PROFILE_URL, headers=headers, json={"payday": 28})

    set_today(monkeypatch, date(2026, 11, 29))

    body = client.get(PROFILE_URL, headers=headers).json()
    assert body["salary_status"] == "awaited"
    assert body["next_expected_date"] == "2026-11-28"


def test_only_a_new_payday_resets_the_date(client, db, user, monkeypatch):
    headers = login(client, user)
    set_today(monkeypatch, date(2026, 11, 1))
    client.put(PROFILE_URL, headers=headers, json={"payday": 5})

    set_today(monkeypatch, date(2026, 11, 20))
    client.put(
        PROFILE_URL,
        headers=headers,
        json={"payday": 5, "employer": "New Name"},
    )
    db.rollback()
    profile = db.get(SalaryProfile, user.id)
    assert profile.payday_set_on == date(2026, 11, 1)

    client.put(PROFILE_URL, headers=headers, json={"payday": 6})
    db.refresh(profile)
    assert profile.payday_set_on == date(2026, 11, 20)


@pytest.mark.parametrize(
    ("paid_at", "status", "expected"),
    [
        # 23:30 UTC on 31 October is already 1 November in Lagos.
        (datetime(2026, 10, 31, 23, 30, tzinfo=UTC), "expected", "2026-12-05"),
        (datetime(2026, 10, 31, 22, 30, tzinfo=UTC), "awaited", "2026-11-05"),
    ],
)
def test_months_are_lagos_months(
    client, db, user, account, provider, monkeypatch, paid_at, status, expected
):
    headers = login(client, user)
    set_today(monkeypatch, date(2026, 11, 1))
    client.put(PROFILE_URL, headers=headers, json={"payday": 5})
    record_salary(db, pay_in(provider, account, paid_at=paid_at).reference)

    set_today(monkeypatch, date(2026, 11, 10))

    body = client.get(PROFILE_URL, headers=headers).json()
    assert body["salary_status"] == status
    assert body["next_expected_date"] == expected


@pytest.mark.parametrize(
    ("today", "payday", "received", "answer"),
    [
        (date(2027, 2, 10), 31, False, (date(2027, 2, 28), "expected")),
        (date(2028, 2, 10), 31, False, (date(2028, 2, 29), "expected")),
        (date(2026, 11, 15), 15, False, (date(2026, 11, 15), "expected")),
        (date(2026, 11, 16), 15, False, (date(2026, 11, 15), "awaited")),
        (date(2026, 12, 28), 28, True, (date(2027, 1, 28), "expected")),
    ],
)
def test_expected_salary(today, payday, received, answer):
    assert expected_salary(today, payday, date(2026, 1, 1), received) == answer


def test_payday_set_after_this_months_date_waits_for_next_month():
    today = date(2026, 11, 20)

    assert expected_salary(today, 5, today, False) == (
        date(2026, 12, 5),
        "expected",
    )


def test_payday_in_short_months():
    assert payday_in(2026, 4, 31) == date(2026, 4, 30)
    assert payday_in(2026, 1, 31) == date(2026, 1, 31)


# --------------------------------------------------
# WEBHOOK SIGNATURE
# --------------------------------------------------

def post_raw(client, body, headers):
    return client.post(WEBHOOK_URL, content=body, headers=headers)


@pytest.mark.parametrize(
    "make_headers",
    [
        lambda body: {},
        lambda body: old_header(body, key="sk_test_wrong"),
        lambda body: old_header(body + b" "),
        lambda body: {"x-paystack-signature": ""},
        # The newer secret isn't set, so its header proves nothing.
        lambda body: new_header(body),
    ],
    ids=["missing", "wrong key", "changed body", "empty", "secret not set"],
)
def test_bad_signatures_are_refused(client, db, account, provider, make_headers):
    body = webhook_body(pay_in(provider, account).reference)
    calls = len(provider.calls)

    response = post_raw(client, body, make_headers(body))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_signature"
    assert len(provider.calls) == calls


def test_an_empty_key_accepts_nothing(client, monkeypatch):
    monkeypatch.setattr(settings, "paystack_secret_key", "")
    body = webhook_body("anything")

    response = post_raw(client, body, old_header(body, key=""))

    assert response.status_code == 401


def test_newer_signature_works(
    client, db, user, account, provider, monkeypatch
):
    monkeypatch.setattr(settings, "paystack_webhook_secret", WEBHOOK_SECRET)
    body = webhook_body(pay_in(provider, account).reference)

    response = post_raw(client, body, new_header(body))

    assert response.status_code == 200
    assert salary_balance(db, user) == SALARY


@pytest.mark.parametrize(
    "make_headers",
    [
        lambda body: new_header(body, age=301),
        lambda body: new_header(body, age=-301),
        lambda body: new_header(body, secret="whsec_wrong"),
        # A bad newer signature isn't rescued by a good older one.
        lambda body: {
            **new_header(body, secret="whsec_wrong"),
            **old_header(body),
        },
    ],
    ids=["too old", "from the future", "wrong secret", "mixed"],
)
def test_bad_newer_signatures_are_refused(client, monkeypatch, make_headers):
    monkeypatch.setattr(settings, "paystack_webhook_secret", WEBHOOK_SECRET)
    body = webhook_body("anything")

    assert post_raw(client, body, make_headers(body)).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b"{}",
        b'"text"',
        json.dumps({"event": "charge.success", "data": {}}).encode(),
        json.dumps({"event": "charge.success", "data": []}).encode(),
        webhook_body(5),
        webhook_body("x" * 101),
    ],
)
def test_broken_webhooks_are_refused(client, provider, body):
    response = post_raw(client, body, old_header(body))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_webhook_payload"
    assert provider.calls == []


def test_other_events_are_ignored(client, db, user, account, provider):
    reference = pay_in(provider, account).reference
    calls = len(provider.calls)

    response = send_webhook(client, reference, event="transfer.success")

    assert response.status_code == 200
    assert len(provider.calls) == calls
    assert salary_balance(db, user) == 0


# --------------------------------------------------
# RECORDING SALARY
# --------------------------------------------------

def test_salary_is_recorded(client, db, user, account, provider):
    headers = login(client, user)
    client.put(
        PROFILE_URL,
        headers=headers,
        json={"payday": 28, "employer": "Talent Nation"},
    )
    payment = pay_in(provider, account)

    response = send_webhook(client, payment.reference)

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert client.get("/api/v1/balances", headers=headers).json() == {
        "currency": "NGN",
        "salary": SALARY,
        "wallets_total": 0,
        "in_transit": 0,
    }

    [row] = salary_rows(db, user)
    assert row.status == "success"
    assert row.amount == SALARY
    # PaySplit pays Paystack's fee, so the user is never charged it.
    assert row.fee == 0
    assert row.source_name == "Talent Nation"
    assert row.provider_reference == payment.reference
    assert row.completed_at == payment.paid_at
    assert audit_count(db, user, "salary_received") == 1
    assert entries(db, row) == [
        ("provider_balance", "credit", payment.fee),
        ("provider_balance", "debit", SALARY),
        ("provider_fees", "debit", payment.fee),
        ("salary", "credit", SALARY),
    ]


def test_the_same_webhook_ten_times(client, db, user, account, provider):
    reference = pay_in(provider, account).reference

    for _ in range(10):
        assert send_webhook(client, reference).status_code == 200

    assert salary_balance(db, user) == SALARY
    assert len(salary_rows(db, user)) == 1


def test_the_same_webhook_at_the_same_moment(db, user, account, provider):
    reference = pay_in(provider, account).reference
    # Hold everyone back until all of them have asked Paystack, so each
    # one still believes the salary is new.
    barrier = threading.Barrier(5)
    real_get_payment = provider.get_payment
    results = []

    def slow_get_payment(ref):
        payment = real_get_payment(ref)
        barrier.wait(timeout=20)
        return payment

    provider.get_payment = slow_get_payment

    def deliver():
        session = TestingSessionLocal()
        try:
            results.append(record_salary(session, reference).id)
        finally:
            session.close()

    threads = [threading.Thread(target=deliver) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 5
    assert len(set(results)) == 1
    assert salary_balance(db, user) == SALARY


def test_two_salaries_add_up(client, db, user, account, provider):
    for amount in (100_000, 250_000):
        send_webhook(client, pay_in(provider, account, amount).reference)

    assert salary_balance(db, user) == 350_000


def test_paystack_is_believed_not_the_webhook(
    client, db, user, account, provider
):
    payment = pay_in(provider, account, 100_000)

    send_webhook(client, payment.reference, amount=100_000_000)

    assert salary_balance(db, user) == 100_000


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "failed"},
        {"status": "pending"},
        {"currency": "USD"},
        {"channel": "card"},
        {"amount": 0},
        {"fee": -1},
        {"account_number": "0000000000"},
        {"account_number": None},
        {"customer_code": "CUS_someone_else"},
        {"customer_code": None},
    ],
    ids=str,
)
def test_payments_that_are_not_salary(
    client, db, user, account, provider, changes
):
    payment = pay_in(provider, account)
    for name, value in changes.items():
        setattr(payment, name, value)

    response = send_webhook(client, payment.reference)

    assert response.status_code == 200
    assert salary_rows(db, user) == []
    assert salary_balance(db, user) == 0


def test_a_payment_paystack_does_not_know(client, provider):
    assert send_webhook(client, "made_up").status_code == 200
    assert provider.calls == ["get_payment"]


def test_paystack_down_then_back(client, db, user, account, provider):
    reference = pay_in(provider, account).reference
    provider.down = True

    response = send_webhook(client, reference)

    # Not a 200, so Paystack sends it again.
    assert response.status_code == 503
    assert salary_rows(db, user) == []

    provider.down = False
    assert send_webhook(client, reference).status_code == 200
    assert salary_balance(db, user) == SALARY


def test_a_payment_without_a_fee(client, db, user, account, provider):
    payment = pay_in(provider, account, fee=0)

    assert send_webhook(client, payment.reference).status_code == 200
    assert salary_balance(db, user) == SALARY


def test_salary_goes_to_the_right_person(client, db, user, account, provider):
    other = create_user(db)
    collection_account_service.create_collection_account(db, other)

    send_webhook(client, pay_in(provider, account).reference)

    assert salary_balance(db, user) == SALARY
    assert salary_balance(db, other) == 0


def test_a_failed_posting_leaves_nothing(
    db, user, account, provider, monkeypatch
):
    """The transaction row and its entries are saved together or not at all."""
    reference = pay_in(provider, account).reference
    journals = db.scalar(select(func.count()).select_from(LedgerJournal))

    def explode(*args, **kwargs):
        raise RuntimeError("stopped halfway")

    monkeypatch.setattr(salary_service, "record_audit", explode)
    with pytest.raises(RuntimeError):
        record_salary(db, reference)

    assert salary_rows(db, user) == []
    assert (
        db.scalar(select(func.count()).select_from(LedgerJournal)) == journals
    )


# --------------------------------------------------
# DEV PAY-IN
# --------------------------------------------------

def test_dev_pay_in(client, db, user, account, provider):
    headers = login(client, user)

    response = client.post(
        PAY_IN_URL, headers=headers, json={"amount": SALARY}
    )

    assert response.status_code == 200
    assert response.json()["amount"] == SALARY
    # It went through the same door as a real payment.
    assert provider.calls[-1] == "get_payment"
    assert salary_balance(db, user) == SALARY


def test_dev_pay_in_needs_an_account(client, user):
    response = client.post(
        PAY_IN_URL, headers=login(client, user), json={"amount": 100}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_salary_account"


def test_dev_pay_in_is_hidden_outside_local(
    client, db, user, account, monkeypatch
):
    headers = login(client, user)
    monkeypatch.setattr(settings, "app_env", "production")

    response = client.post(PAY_IN_URL, headers=headers, json={"amount": 100})

    assert response.status_code == 404
    assert salary_balance(db, user) == 0


def test_dev_pay_in_is_hidden_with_real_paystack(
    client, db, user, account, monkeypatch
):
    headers = login(client, user)
    monkeypatch.setattr(dev_service, "get_payment_provider", object)

    response = client.post(PAY_IN_URL, headers=headers, json={"amount": 100})

    assert response.status_code == 404


def test_lagos_is_one_hour_ahead():
    assert LAGOS.utcoffset(datetime(2026, 7, 1)) == timedelta(hours=1)
