"""The admin area: overview, users, salary payments and test pay-ins."""

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import sessionmaker

import scripts.create_admin as admin_script
from app.api.routes.admin import router
from app.core.client import ClientInfo
from app.core.config import settings
from app.integrations.payments.fake import FakePaymentProvider
from app.integrations.payments.paystack import PaystackProvider
from app.models.admin_pay_in import AdminPayIn
from app.models.audit_event import AuditEvent
from app.models.kyc_verification import KycVerification
from app.models.salary import CollectionAccount, SalaryProfile
from app.models.transaction import Transaction
from app.schemas.admin import PayInRequest
from app.services import (
    admin_pay_ins,
    admin_users,
    collection_account,
    dev,
    pay_in_matching,
    salary,
)
from app.services.kyc import decided_by
from app.services.ledger import check_ledger, get_user_balances
from app.services.pay_in_matching import expire_old_pay_ins
from app.services.salary import record_salary
from app.services.splits import split_if_due
from app.worker import JOBS
from tests.conftest import TestingSessionLocal, engine
from tests.helpers import (
    add_beneficiary,
    add_rule,
    add_wallet,
    at_the_same_moment,
    create_user,
    login,
    pay,
)

ADMIN = "/api/v1/admin"
SALARY = 25_000_000


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    fake = FakePaymentProvider()
    for module in (salary, collection_account, dev, admin_pay_ins):
        monkeypatch.setattr(module, "get_payment_provider", lambda: fake)
    return fake


@pytest.fixture
def paystack(monkeypatch, provider):
    """Paystack in test mode: money doesn't arrive by itself.

    Its answers still come from the fake, so nothing leaves this machine.
    """
    real = PaystackProvider.__new__(PaystackProvider)
    monkeypatch.setattr(admin_pay_ins, "get_payment_provider", lambda: real)
    monkeypatch.setattr(settings, "payment_provider", "paystack")
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_123")
    return provider


@pytest.fixture
def admin(db):
    user = create_user(db, verified=False)
    user.role = "admin"
    db.commit()
    return user


@pytest.fixture
def headers(client, admin):
    return login(client, admin)


@pytest.fixture
def user(db):
    """Verified, with a salary account."""
    user = create_user(db)
    collection_account.create_collection_account(db, user)
    return user


def get(client, headers, path, expected=200, **params):
    response = client.get(f"{ADMIN}{path}", headers=headers, params=params)
    assert response.status_code == expected, response.text
    return response.json()


def start(client, headers, user, amount=SALARY, key=None, status=201):
    response = client.post(
        f"{ADMIN}/pay-ins",
        headers={**headers, "Idempotency-Key": key or uuid4().hex},
        json={"user_id": str(user.id), "amount": amount},
    )
    assert response.status_code == status, response.text
    return response.json()


def ids(page):
    return [item["id"] for item in page["items"]]


def account_number(db, user):
    return db.scalar(
        select(CollectionAccount.account_number).where(
            CollectionAccount.user_id == user.id
        )
    )


def audits(db, admin, action):
    return db.scalars(
        select(AuditEvent).where(
            AuditEvent.user_id == admin.id, AuditEvent.action == action
        )
    ).all()


# ---------------------------------------------------------
# WHO GETS IN
# ---------------------------------------------------------

ROUTES = [
    (method, re.sub(r"\{\w+\}", str(uuid4()), route.path))
    for route in router.routes
    for method in route.methods
]


def test_every_admin_route_is_in_the_list():
    assert len(ROUTES) == 15


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_only_admins_get_in(client, db, user, method, path):
    url = f"/api/v1{path}"
    assert client.request(method, url).status_code == 401

    response = client.request(method, url, headers=login(client, user))
    assert response.status_code == 403


def test_the_old_welcome_endpoint_is_gone(client, headers):
    get(client, headers, "/dashboard", 404)


def test_admin_from_the_script_can_sign_in(client, db, monkeypatch, outbox):
    email = f"boss_{uuid4().hex[:8]}@example.com"
    answers = iter([email, "Ada", "Boss"])
    monkeypatch.setattr("builtins.input", lambda _="": next(answers))
    monkeypatch.setattr(admin_script, "getpass", lambda _="": "AdminTest123")
    monkeypatch.setattr(
        admin_script,
        "SessionLocal",
        sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
    )
    admin_script.create_admin()

    sign_in = {"email": email, "password": "AdminTest123"}
    refused = client.post("/api/v1/auth/login", json=sign_in)
    assert refused.status_code == 403

    client.post("/api/v1/auth/verifyemail/resend", json={"email": email})
    code = re.search(r"\d{6}", outbox[-1]["text"]).group()
    client.post(
        "/api/v1/auth/verifyemail", json={"email": email, "code": code}
    )

    token = client.post("/api/v1/auth/login", json=sign_in).json()
    get(
        client,
        {"Authorization": f"Bearer {token['access_token']}"},
        "/overview",
    )


# ---------------------------------------------------------
# OVERVIEW
# ---------------------------------------------------------

def test_overview_counts(client, headers, db, provider):
    before = get(client, headers, "/overview")

    verified = create_user(db)
    waiting = create_user(db, verified=False)
    db.add(KycVerification(user_id=waiting.id, status="pending_review"))
    trying = create_user(db, verified=False)
    db.add(KycVerification(user_id=trying.id, status="action_required"))
    create_user(db, verified=False)
    db.commit()
    boss = create_user(db)
    boss.role = "admin"
    db.commit()

    # Splitting it isn't more salary.
    add_rule(db, verified, add_wallet(db, verified), amount=50)
    split_if_due(db, record_salary(db, pay(db, provider, verified, 100)))
    record_salary(db, pay(db, provider, verified, 200))

    after = get(client, headers, "/overview")
    users = {
        name: after["users"][name] - before["users"][name]
        for name in ("total", "verified", "pending_review", "unverified")
    }
    # The new admin isn't in any of them.
    assert users == {
        "total": 4,
        "verified": 1,
        "pending_review": 1,
        "unverified": 2,
    }
    assert after["users"]["verified_percent"] == (
        after["users"]["verified"] * 100 // after["users"]["total"]
    )
    paid = after["salary_paid"]
    assert paid["total"] - before["salary_paid"]["total"] == 300
    assert paid["users_paid"] - before["salary_paid"]["users_paid"] == 1
    assert (
        paid["from_test_pay_ins"]
        == before["salary_paid"]["from_test_pay_ins"]
    )


def test_each_card_matches_its_list(client, headers, db, user):
    counts = get(client, headers, "/overview")["users"]

    assert get(client, headers, "/users")["total"] == counts["total"]
    for group in ("verified", "pending_review", "unverified"):
        page = get(client, headers, "/users", verification=group)
        assert page["total"] == counts[group]


def test_overview_lists_are_newest_first(client, headers, db, provider, user):
    record_salary(db, pay(db, provider, user, 100))
    newest = record_salary(db, pay(db, provider, user, 200))

    overview = get(client, headers, "/overview")

    assert overview["recent_users"][0]["id"] == str(user.id)
    assert overview["recent_salary_payments"][0]["id"] == str(newest.id)
    assert len(overview["recent_users"]) <= 5
    assert len(overview["recent_salary_payments"]) <= 5


# ---------------------------------------------------------
# USERS
# ---------------------------------------------------------

def test_user_row(client, headers, db, provider, user):
    user.country = "NG"
    db.add(
        SalaryProfile(
            user_id=user.id,
            monthly_salary=SALARY,
            payday=28,
            payday_set_on=datetime.now(UTC).date(),
        )
    )
    db.commit()
    record_salary(db, pay(db, provider, user, 700))

    [row] = get(client, headers, "/users", q=user.email)["items"]

    assert row["name"] == "Paul Clarke"
    assert row["kyc_status"] == "approved"
    assert row["salary_account"]["account_number_masked"] == (
        "******" + account_number(db, user)[-4:]
    )
    assert (row["total_received"], row["monthly_salary"], row["payday"]) == (
        700,
        SALARY,
        28,
    )
    assert row["paid_this_month"] is True
    assert row["pay_in"] == {"allowed": True, "reason": None}


def test_paid_last_month_is_not_this_month(client, headers, db, provider, user):
    salary_ = record_salary(db, pay(db, provider, user, 700))
    db.execute(
        update(Transaction)
        .where(Transaction.id == salary_.id)
        .values(completed_at=datetime.now(UTC) - timedelta(days=40))
    )
    db.commit()

    [row] = get(client, headers, "/users", q=user.email)["items"]

    assert row["total_received"] == 700
    assert row["paid_this_month"] is False


def test_search_by_full_name_and_escaping(client, headers, db, user):
    name = f"Zed{uuid4().hex[:6]}"
    user.first_name = name
    db.commit()

    assert ids(get(client, headers, "/users", q=f"{name} cla")) == [
        str(user.id)
    ]
    # % is a letter here, not "anything".
    assert get(client, headers, "/users", q="%%")["total"] == 0
    get(client, headers, "/users", 422, q="z")


def test_admins_are_not_users(client, headers, admin):
    assert get(client, headers, "/users", q=admin.email)["total"] == 0
    for tab in (
        "",
        "/transactions",
        "/split-rules",
        "/splits",
        "/wallets",
        "/beneficiaries",
    ):
        get(client, headers, f"/users/{admin.id}{tab}", 404)


def test_why_a_pay_in_is_not_allowed(client, headers, db, user):
    unverified = create_user(db, verified=False)
    no_account = create_user(db)
    pending = create_user(db)
    db.add(CollectionAccount(user_id=pending.id, status="pending"))
    blocked = create_user(db)
    collection_account.create_collection_account(db, blocked)
    blocked.is_active = False
    db.commit()

    for person, reason in (
        (unverified, "kyc_not_approved"),
        (no_account, "no_salary_account"),
        (pending, "account_inactive"),
        (blocked, "account_inactive"),
        (user, None),
    ):
        [row] = get(client, headers, "/users", q=person.email)["items"]
        assert row["pay_in"] == {"allowed": reason is None, "reason": reason}


def test_user_detail(client, headers, db, provider, user):
    kyc = db.scalars(
        select(KycVerification).where(KycVerification.user_id == user.id)
    ).one()
    kyc.id_type, kyc.id_last4 = "bvn", "0081"
    kyc.legal_first_name, kyc.legal_last_name = "PAUL", "CLARKE"
    kyc.name_matches, kyc.approved_at = True, datetime.now(UTC)
    wallet = add_wallet(db, user)
    mum = add_beneficiary(db, user)
    add_beneficiary(db, user, "Dad")
    add_beneficiary(db, create_user(db), "Not theirs")
    add_rule(db, user, wallet, amount=400)
    add_rule(db, user, mum, amount=100, status="draft")
    split_if_due(db, record_salary(db, pay(db, provider, user, 1000)))

    detail = get(client, headers, f"/users/{user.id}")

    assert detail["wallets"] == {"count": 1, "total_balance": 400}
    assert detail["beneficiaries"] == {"count": 2, "categories": 1}
    assert detail["active_rules"] == 1
    assert detail["total_received"] == 1000
    assert detail["kyc"]["id_number_masked"] == "*******0081"
    assert detail["kyc"]["legal_name"] == "PAUL CLARKE"
    assert detail["kyc"]["reviewed_by"] == "automatic"
    assert detail["kyc"]["reviewed_at"] is not None


def test_detail_of_a_user_who_did_nothing(client, headers, db):
    newcomer = create_user(db, verified=False)

    detail = get(client, headers, f"/users/{newcomer.id}")

    assert detail["kyc_status"] == detail["kyc"]["status"] == "not_started"
    assert detail["salary_account"] is None
    assert detail["kyc"]["reviewed_by"] is None
    assert detail["paid_this_month"] is False
    # Looking must not create anything.
    assert not db.scalars(
        select(KycVerification).where(KycVerification.user_id == newcomer.id)
    ).all()


def test_opening_a_user_is_written_down(client, headers, db, admin, user):
    get(client, headers, "/users", q=user.email)
    get(client, headers, f"/users/{user.id}/wallets")
    assert audits(db, admin, "admin_viewed_user") == []

    get(client, headers, f"/users/{user.id}")

    [row] = audits(db, admin, "admin_viewed_user")
    assert row.details == {"user_id": str(user.id)}
    assert row.ip is not None


@pytest.mark.parametrize(
    ("status", "name_matches", "reason", "who"),
    [
        ("approved", True, None, "automatic"),
        ("approved", False, None, "admin"),
        ("rejected", False, "rejected_by_review", "admin"),
        ("rejected", None, "identity_in_use", "automatic"),
        ("pending_review", False, None, None),
        ("not_started", None, None, None),
    ],
)
def test_who_decided(status, name_matches, reason, who):
    row = KycVerification(
        status=status, name_matches=name_matches, failure_reason=reason
    )
    assert decided_by(row) == who


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_review_says_who_and_about_whom(
    client, headers, db, admin, decision
):
    person = create_user(db, verified=False)
    db.add(
        KycVerification(
            user_id=person.id, status="pending_review", name_matches=False
        )
    )
    db.commit()

    client.post(
        f"{ADMIN}/kyc/{person.id}/review",
        headers=headers,
        json={"decision": decision},
    )

    kyc = get(client, headers, f"/users/{person.id}")["kyc"]
    assert kyc["reviewed_by"] == "admin"
    assert kyc["reviewed_at"] is not None
    [row] = audits(db, admin, "admin_kyc_review")
    assert row.details == {"user_id": str(person.id), "decision": decision}


def test_tabs_show_what_the_user_sees(client, headers, db, provider, user):
    wallet, mum = add_wallet(db, user), add_beneficiary(db, user)
    add_rule(db, user, wallet, amount=400, priority=1)
    add_rule(db, user, mum, amount=5000, priority=2)
    split_if_due(db, record_salary(db, pay(db, provider, user, 1000)))
    own = login(client, user)

    for tab in ("split-rules", "splits", "wallets", "beneficiaries"):
        theirs = client.get(f"/api/v1/{tab}", headers=own).json()
        ours = get(client, headers, f"/users/{user.id}/{tab}")
        assert theirs == ours
        assert ours

    [split] = get(client, headers, f"/users/{user.id}/splits")["items"]
    detail = get(client, headers, f"/users/{user.id}/splits/{split['id']}")
    assert [a["reason"] for a in detail["allocations"]] == [
        None,
        "insufficient_funds",
    ]

    theirs = client.get("/api/v1/transactions", headers=own).json()
    ours = get(client, headers, f"/users/{user.id}/transactions")
    assert ids(ours) == ids(theirs)
    assert len(ids(ours)) == 2
    only = get(
        client, headers, f"/users/{user.id}/transactions", type="salary_in"
    )
    assert only["total"] == 1


def test_a_split_is_only_found_under_its_own_user(
    client, headers, db, provider, user
):
    add_rule(db, user, add_wallet(db, user), amount=400)
    split_if_due(db, record_salary(db, pay(db, provider, user, 1000)))
    [split] = get(client, headers, f"/users/{user.id}/splits")["items"]

    other = create_user(db)
    get(client, headers, f"/users/{other.id}/splits/{split['id']}", 404)
    assert get(client, headers, f"/users/{other.id}/splits")["total"] == 0


def test_no_secrets_in_any_answer(
    client, headers, db, provider, user, admin
):
    kyc = db.scalars(
        select(KycVerification).where(KycVerification.user_id == user.id)
    ).one()
    kyc.id_number_hash, kyc.id_last4 = uuid4().hex * 2, "0081"
    kyc.reference = f"ref-{uuid4().hex}"
    db.commit()
    mum = add_beneficiary(db, user)
    add_rule(db, user, mum, amount=400)
    pay_in = start(client, headers, user, 1000)
    split = pay_in["split"]["id"]
    salary_id = pay_in["salary_payment_id"]

    paths = [
        "/overview",
        "/users",
        f"/users/{user.id}",
        f"/users/{user.id}/transactions",
        f"/users/{user.id}/split-rules",
        f"/users/{user.id}/splits",
        f"/users/{user.id}/splits/{split}",
        f"/users/{user.id}/wallets",
        f"/users/{user.id}/beneficiaries",
        "/salary-payments",
        f"/salary-payments/{salary_id}",
        "/pay-ins",
        f"/pay-ins/{pay_in['id']}",
    ]
    # A new page must be added here, too. The two others are POSTs.
    assert len(paths) == len(ROUTES) - 2

    for path in paths:
        answer = client.get(f"{ADMIN}{path}", headers=headers).text
        for secret in (
            account_number(db, user),
            mum.account_number,
            user.password_hash,
            kyc.id_number_hash,
            kyc.reference,
        ):
            assert secret not in answer, path


def count_queries(work):
    seen = []

    def note(*_):
        seen.append(1)

    event.listen(engine, "before_cursor_execute", note)
    try:
        work()
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return len(seen)


def test_lists_take_the_same_queries_for_any_number(db, provider, user):
    def users(count):
        with TestingSessionLocal() as session:
            return len(admin_users.recent_users(session, count))

    for _ in range(20):
        person = create_user(db)
        record_salary(db, pay(db, provider, person, 100))

    assert users(20) == 20
    assert count_queries(lambda: users(2)) == count_queries(lambda: users(20))


# ---------------------------------------------------------
# SALARY PAYMENTS
# ---------------------------------------------------------

def test_salary_payments_and_search(client, headers, db, provider, user):
    reference = pay(db, provider, user, 900)
    paid = record_salary(db, reference)
    other = create_user(db)
    record_salary(db, pay(db, provider, other, 800))

    for q in (user.email, paid.reference, reference):
        [row] = get(client, headers, "/salary-payments", q=q)["items"]
        assert row["id"] == str(paid.id)
        assert row["user"]["email"] == user.email
        assert row["provider_reference"] == reference
        assert row["is_test"] is False
        assert row["split_status"] is None

    today = datetime.now(UTC).date()
    for params, found in (
        ({"status": "success"}, 1),
        ({"status": "failed"}, 0),
        ({"from": str(today - timedelta(days=1))}, 1),
        ({"to": str(today - timedelta(days=2))}, 0),
    ):
        page = get(
            client, headers, "/salary-payments", q=user.email, **params
        )
        assert page["total"] == found

    get(
        client,
        headers,
        "/salary-payments",
        422,
        **{"from": "2026-02-02", "to": "2026-02-01"},
    )


def test_only_salaries_are_salary_payments(
    client, headers, db, provider, user
):
    add_rule(db, user, add_wallet(db, user), amount=400)
    split_if_due(db, record_salary(db, pay(db, provider, user, 1000)))

    [row] = get(client, headers, "/salary-payments", q=user.email)["items"]
    assert row["split_status"] == "successful"

    detail = get(client, headers, f"/salary-payments/{row['id']}")
    assert detail["remaining"] == 600
    assert detail["split"]["allocations"][0]["actual_amount"] == 400
    assert detail["pay_in_id"] is None

    wallet_payment = detail["split"]["allocations"][0]["transaction_id"]
    get(client, headers, f"/salary-payments/{wallet_payment}", 404)


# ---------------------------------------------------------
# TEST PAY-INS, OFFLINE
# ---------------------------------------------------------

def test_start_confirm_split(client, headers, db, admin, user):
    wallet, mum = add_wallet(db, user), add_beneficiary(db, user)
    add_rule(db, user, wallet, amount=400, priority=1)
    add_rule(db, user, mum, amount=5000, priority=2)

    pay_in = start(client, headers, user, 1000)

    assert pay_in["status"] == "confirmed"
    assert (pay_in["amount_submitted"], pay_in["amount_confirmed"]) == (
        1000,
        1000,
    )
    assert pay_in["admin"]["id"] == str(admin.id)
    assert pay_in["user"]["id"] == str(user.id)
    assert pay_in["pay_to"] is None
    assert pay_in["remaining"] == 600
    assert [
        (a["requested_amount"], a["actual_amount"], a["status"], a["reason"])
        for a in pay_in["split"]["allocations"]
    ] == [
        (400, 400, "success", None),
        (5000, 0, "skipped", "insufficient_funds"),
    ]
    assert get(client, headers, f"/pay-ins/{pay_in['id']}") == pay_in
    assert ids(get(client, headers, "/pay-ins"))[0] == pay_in["id"]

    detail = get(
        client, headers, f"/salary-payments/{pay_in['salary_payment_id']}"
    )
    assert detail["is_test"] is True
    assert detail["pay_in_id"] == pay_in["id"]
    flags = {
        item["type"]: item["is_test"]
        for item in get(client, headers, f"/users/{user.id}/transactions")[
            "items"
        ]
    }
    assert flags == {"salary_in": True, "wallet_allocation": False}

    [row] = audits(db, admin, "admin_pay_in_started")
    assert row.details == {
        "pay_in_id": pay_in["id"],
        "user_id": str(user.id),
        "amount": 1000,
    }
    assert check_ledger(db) == []


def test_overview_says_how_much_was_a_test(client, headers, db, user):
    before = get(client, headers, "/overview")["salary_paid"]
    start(client, headers, user, 1000)
    after = get(client, headers, "/overview")["salary_paid"]

    assert after["total"] - before["total"] == 1000
    assert after["from_test_pay_ins"] - before["from_test_pay_ins"] == 1000


def test_no_rules_means_no_split(client, headers, user):
    pay_in = start(client, headers, user, 1000)

    assert pay_in["status"] == "confirmed"
    assert pay_in["split"] is None
    assert pay_in["remaining"] == 1000


def test_not_eligible_saves_nothing(client, headers, db, provider):
    for person in (create_user(db, verified=False), create_user(db)):
        error = start(client, headers, person, status=409)
        assert error["error"]["code"] == "user_not_eligible"
        assert not db.scalars(
            select(AdminPayIn).where(AdminPayIn.user_id == person.id)
        ).all()
    assert provider.payments == {}


def test_bad_requests(client, headers, admin, user):
    assert start(client, headers, admin, status=404)
    for amount in (0, -5, 10**12 + 1, 1.5):
        start(client, headers, user, amount, status=422)

    for key in ({}, {"Idempotency-Key": "x" * 65}):
        response = client.post(
            f"{ADMIN}/pay-ins",
            headers={**headers, **key},
            json={"user_id": str(user.id), "amount": 100},
        )
        assert response.status_code == 422


def test_same_key_twice_is_one_pay_in(client, headers, db, provider, user):
    first = start(client, headers, user, 1000, key="k1")
    assert start(client, headers, user, 1000, key="k1") == first
    assert len(provider.payments) == 1

    error = start(client, headers, user, 2000, key="k1", status=409)
    assert error["error"]["code"] == "idempotency_key_reused"
    other = create_user(db)
    start(client, headers, other, 1000, key="k1", status=409)


def test_two_admins_may_use_the_same_key(client, headers, db, user):
    boss = create_user(db, verified=False)
    boss.role = "admin"
    db.commit()

    first = start(client, headers, user, 1000, key="same")
    second = start(client, login(client, boss), user, 1000, key="same")
    assert first["id"] != second["id"]


def test_same_key_at_the_same_moment(db, provider, admin, user):
    data = PayInRequest(user_id=user.id, amount=1000)

    def tap(session):
        return admin_pay_ins.start_pay_in(
            session, session.merge(admin), data, "double", ClientInfo()
        ).id

    results = at_the_same_moment(*[tap] * 6)

    assert len(results) == 6
    assert len(set(results)) == 1
    assert len(provider.payments) == 1


# ---------------------------------------------------------
# TEST PAY-INS, WITH PAYSTACK
# ---------------------------------------------------------

def test_starting_moves_no_money(client, headers, db, paystack, user):
    before = get_user_balances(db, user)

    pay_in = start(client, headers, user)

    assert pay_in["status"] == "submitted"
    assert get_user_balances(db, user) == before
    assert paystack.payments == {}
    for field in (
        "amount_confirmed",
        "split",
        "split_status",
        "remaining",
        "confirmed_at",
        "salary_payment_id",
    ):
        assert pay_in[field] is None
    # The one place with a full number: the admin has to pay into it.
    assert pay_in["pay_to"]["account_number"] == account_number(db, user)
    assert "₦250,000" in pay_in["pay_to"]["instructions"]
    assert account_number(db, user) not in str(
        get(client, headers, "/pay-ins")
    )


def test_the_webhook_confirms_it(client, headers, db, paystack, user):
    add_rule(db, user, add_wallet(db, user), bp=1000)
    pay_in = start(client, headers, user, 1000)

    reference = pay(db, paystack, user, 1000)
    split_if_due(db, record_salary(db, reference))

    after = get(client, headers, f"/pay-ins/{pay_in['id']}")
    assert after["status"] == "confirmed"
    assert after["provider_reference"] == reference
    assert after["pay_to"] is None
    assert after["split"]["status"] == "successful"
    assert after["remaining"] == 900


def test_another_amount_or_user_does_not_confirm(
    client, headers, db, paystack, user
):
    pay_in = start(client, headers, user, 1000)
    other = create_user(db)

    different = record_salary(db, pay(db, paystack, user, 999))
    record_salary(db, pay(db, paystack, other, 1000))

    after = get(client, headers, f"/pay-ins/{pay_in['id']}")
    assert after["status"] == "submitted"
    detail = get(client, headers, f"/salary-payments/{different.id}")
    assert detail["is_test"] is False


def make_older(db, pay_in, **age):
    db.execute(
        update(AdminPayIn)
        .where(AdminPayIn.id == pay_in["id"])
        .values(created_at=datetime.now(UTC) - timedelta(**age))
    )
    db.commit()


def test_the_oldest_waiting_one_is_confirmed(
    client, headers, db, paystack, user
):
    newer = start(client, headers, user, 1000)
    older = start(client, headers, user, 1000)
    make_older(db, older, hours=23)
    too_old = start(client, headers, user, 1000)
    make_older(db, too_old, hours=25)

    record_salary(db, pay(db, paystack, user, 1000))

    statuses = [
        get(client, headers, f"/pay-ins/{p['id']}")["status"]
        for p in (older, newer, too_old)
    ]
    assert statuses == ["confirmed", "submitted", "submitted"]


def test_one_pay_in_is_never_two_salaries(
    client, headers, db, paystack, user
):
    pay_in = start(client, headers, user, 1000)
    references = [pay(db, paystack, user, 1000) for _ in range(4)]

    results = at_the_same_moment(
        *[
            lambda session, r=reference: record_salary(session, r).id
            for reference in references
        ]
    )

    assert len(set(results)) == 4
    assert get_user_balances(db, user).salary == 4000
    linked = db.scalars(
        select(AdminPayIn.transaction_id).where(
            AdminPayIn.user_id == user.id
        )
    ).all()
    assert len(linked) == 1
    assert linked[0] in results
    after = get(client, headers, f"/pay-ins/{pay_in['id']}")
    assert after["amount_confirmed"] == 1000


def test_a_confirmed_one_keeps_its_salary(
    client, headers, db, paystack, user
):
    pay_in = start(client, headers, user, 1000)
    first = record_salary(db, pay(db, paystack, user, 1000))
    record_salary(db, pay(db, paystack, user, 1000))

    after = get(client, headers, f"/pay-ins/{pay_in['id']}")
    assert after["salary_payment_id"] == str(first.id)


def test_a_matching_problem_never_loses_the_salary(
    db, provider, user, monkeypatch, caplog
):
    reference = pay(db, provider, user, 1000)

    # The database refuses to divide by zero.
    monkeypatch.setattr(
        pay_in_matching,
        "select",
        lambda column: select(column).where(text("1/0 = 1")),
    )
    paid = record_salary(db, reference)

    assert "Pay-in not matched" in caplog.text
    with TestingSessionLocal() as session:
        assert session.get(Transaction, paid.id) is not None
        assert get_user_balances(session, user).salary == 1000
        assert check_ledger(session) == []


def test_the_worker_expires_old_ones(client, headers, db, paystack, user):
    old = start(client, headers, user, 1000)
    make_older(db, old, hours=25)
    young = start(client, headers, user, 1000)
    make_older(db, young, hours=23)
    done = start(client, headers, user, 500)
    record_salary(db, pay(db, paystack, user, 500))
    make_older(db, done, hours=25)

    expire_old_pay_ins(TestingSessionLocal)

    statuses = [
        get(client, headers, f"/pay-ins/{p['id']}")["status"]
        for p in (old, young, done)
    ]
    assert statuses == ["expired", "submitted", "confirmed"]
    assert get(client, headers, f"/pay-ins/{old['id']}")["pay_to"] is None
    assert expire_old_pay_ins in JOBS


@pytest.mark.parametrize("key", ["sk_live_123", "", "pk_test_123"])
def test_real_money_is_refused(
    client, headers, db, paystack, monkeypatch, user, key
):
    monkeypatch.setattr(settings, "paystack_secret_key", key)

    error = start(client, headers, user, status=403)

    assert error["error"]["code"] == "test_mode_only"
    assert not db.scalars(
        select(AdminPayIn).where(AdminPayIn.user_id == user.id)
    ).all()
