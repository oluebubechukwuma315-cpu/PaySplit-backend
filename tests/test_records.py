"""The dashboard, the history, receipts and statements.

All of it only reads. The numbers must match the ledger.
"""

import csv
import io
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fontTools.ttLib import TTFont
from sqlalchemy import event, func, select, update

import app.services.collection_account as collection_account_service
import app.services.salary as salary_service
from app.core.client import ClientInfo
from app.core.clock import lagos_midnight, lagos_today
from app.core.config import settings
from app.core.limiter import limiter
from app.integrations.payments.fake import (
    FAILING_ACCOUNT,
    FakePaymentProvider,
)
from app.models.ledger import LedgerAccount, LedgerJournal
from app.models.salary import SalaryProfile
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.services import dashboard as dashboard_service
from app.services import documents, payouts
from app.services import splits as split_service
from app.services import statements as statement_service
from app.services import transactions as transaction_service
from app.services import wallet as wallet_service
from app.services.ledger import check_ledger, get_user_balances
from tests.conftest import TestingSessionLocal, engine
from tests.helpers import (
    add_beneficiary,
    add_rule,
    add_wallet,
    create_user,
    login,
    pay,
)

A = "/api/v1"
SALARY = 1_000_000


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

@pytest.fixture(autouse=True)
def provider(monkeypatch):
    fake = FakePaymentProvider()
    for module in (collection_account_service, salary_service, payouts):
        monkeypatch.setattr(module, "get_payment_provider", lambda: fake)

    monkeypatch.setattr(settings, "tier1_single_transfer_limit", 10**12)
    monkeypatch.setattr(settings, "tier1_daily_outgoing_limit", 10**12)
    return fake


@pytest.fixture(autouse=True)
def clean(db):
    """Don't send other tests' transfers, and leave the ledger healthy."""
    db.execute(update(Transfer).values(next_attempt_at=None))
    db.commit()
    yield
    db.rollback()
    assert check_ledger(db) == []


@pytest.fixture
def user(db):
    return create_user(db)


@pytest.fixture
def headers(client, user):
    return login(client, user)


def salary(db, provider, user, amount=SALARY, split=True):
    payin = salary_service.record_salary(db, pay(db, provider, user, amount))
    if split:
        split_service.run_split(db, payin.id, "auto")
    return payin


def send_transfers():
    payouts.send_due_transfers(TestingSessionLocal)


def move_in_time(db, transaction, when, kind=None):
    """The ledger refuses changes, so go around it."""
    db.execute(
        update(Transaction)
        .where(Transaction.id == transaction.id)
        .values(created_at=when, completed_at=when)
    )
    query = update(LedgerJournal).where(
        LedgerJournal.transaction_id == transaction.id
    )
    if kind:
        query = query.where(LedgerJournal.kind == kind)
    db.execute(query.values(created_at=when))
    db.commit()


def rows_of(db, user, **where):
    db.rollback()
    return db.scalars(
        select(Transaction)
        .where(Transaction.user_id == user.id)
        .filter_by(**where)
        .order_by(Transaction.amount)
        .execution_options(populate_existing=True)
    ).all()


def add_transaction(db, user, **changes):
    row = Transaction(
        user_id=user.id,
        **{
            "reference": f"pay-{uuid4().hex[:20]}",
            "type": "wallet_allocation",
            "status": "success",
            "amount": 100,
            "completed_at": datetime.now(UTC),
            **changes,
        },
    )
    db.add(row)
    db.commit()
    return row


def get(client, headers, path, **params):
    response = client.get(A + path, headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def error_code(response):
    return response.json()["error"]["code"]


# --------------------------------------------------
# DASHBOARD
# --------------------------------------------------

def test_everything_needs_a_login(client):
    for path in (
        "/dashboard",
        "/dashboard/cash-flow?from=2026-01&to=2026-02",
        "/transactions",
        f"/transactions/{uuid4()}",
        f"/transactions/{uuid4()}/receipt",
        "/statements?from=2026-01-01&to=2026-01-31",
    ):
        assert client.get(A + path).status_code == 401


def test_a_new_user_sees_zeros(client, db):
    user = create_user(db, verified=False)
    headers = login(client, user)
    found = get(client, headers, "/dashboard")

    assert found["setup"]["percent"] == 33
    assert found["salary_account"] == {
        "status": "not_created",
        "account_number_masked": None,
        "account_name": None,
        "balance": 0,
    }
    assert found["salary_received"] == 0
    assert found["allocated"]["percent_of_salary"] is None
    assert found["remaining"] == {"amount": 0, "percent": None}
    assert found["wallets"] == {
        "total": 0, "count": 0, "with_target": 0, "items": [],
    }
    assert found["next_split"] == {
        "date": None, "salary_status": "not_set", "funds": "unavailable",
    }
    assert found["recent_transactions"] == []
    assert get(client, headers, "/transactions")["items"] == []

    statement = client.get(
        f"{A}/statements?from=2026-01-01&to=2026-01-31", headers=headers
    )
    assert statement.status_code == 200

    # Looking around must not write anything.
    assert db.scalar(
        select(func.count(LedgerAccount.id)).where(
            LedgerAccount.user_id == user.id
        )
    ) == 0


def test_one_salary_and_one_split(client, db, user, headers, provider):
    rent = add_wallet(db, user)
    rent.target_amount = 1_000_000
    db.commit()
    add_rule(db, user, rent, amount=500_000)
    add_rule(db, user, add_beneficiary(db, user), amount=220_000)
    db.add(
        SalaryProfile(user_id=user.id, payday=28, payday_set_on=lagos_today())
    )
    db.commit()
    salary(db, provider, user)

    # Mum's money is still on its way, so it isn't counted as sent.
    found = get(client, headers, "/dashboard")
    assert found["allocated"]["to_beneficiaries"] == 0
    assert found["allocated"]["percent_of_salary"] == 50
    assert found["salary_account"]["balance"] == 280_000

    send_transfers()
    found = get(client, headers, "/dashboard")

    # The wallet's money isn't income.
    assert found["salary_received"] == SALARY
    assert found["allocated"] == {
        "total": 720_000,
        "to_wallets": 500_000,
        "to_beneficiaries": 220_000,
        "percent_of_salary": 72,
        "active_rules": 2,
    }
    assert found["remaining"] == {"amount": 280_000, "percent": 28}
    assert found["setup"]["percent"] == 100
    assert found["salary_account"]["status"] == "active"
    assert found["salary_account"]["account_number_masked"].startswith("*")
    assert len(found["salary_account"]["account_number_masked"]) == 10
    assert found["wallets"]["total"] == 500_000
    assert found["wallets"]["with_target"] == 1
    assert found["wallets"]["items"][0]["progress_percent"] == 50
    assert found["next_split"]["salary_status"] == "expected"
    assert len(found["recent_transactions"]) == 3

    today = lagos_today()
    assert found["period"]["from"] == str(today.replace(day=1))
    assert found["period"]["to"][:7] == str(today)[:7]


def test_other_peoples_money_is_not_counted(
    client, db, user, headers, provider
):
    other = create_user(db)
    add_rule(db, other, add_wallet(db, other), amount=300_000)
    salary(db, provider, other)
    salary(db, provider, user, amount=100, split=False)

    found = get(client, headers, "/dashboard")
    assert found["salary_received"] == 100
    assert found["salary_account"]["balance"] == 100
    assert found["allocated"]["total"] == 0
    assert found["allocated"]["active_rules"] == 0
    assert found["wallets"]["total"] == 0


def test_money_counts_on_the_day_it_arrived(client, db, user, headers):
    """Sent on 31 May, arrived on 1 June."""
    add_transaction(
        db,
        user,
        type="beneficiary_transfer",
        created_at=lagos_midnight(date(2026, 5, 31)),
        completed_at=lagos_midnight(date(2026, 6, 1)),
    )

    def sent_in(first, last):
        return get(
            client, headers, "/dashboard", **{"from": first, "to": last}
        )["allocated"]["to_beneficiaries"]

    assert sent_in("2026-05-01", "2026-05-31") == 0
    assert sent_in("2026-06-01", "2026-06-30") == 100


def test_failed_and_reversed_money_is_not_sent(
    client, db, user, headers, provider
):
    failing = add_beneficiary(db, user, "Closed")
    failing.account_number = FAILING_ACCOUNT
    db.commit()
    add_rule(db, user, failing, amount=200_000)
    salary(db, provider, user)
    send_transfers()
    add_transaction(db, user, type="beneficiary_transfer", status="reversed")

    found = get(client, headers, "/dashboard")
    assert found["allocated"]["total"] == 0
    assert found["remaining"] == {"amount": SALARY, "percent": 100}


def test_more_went_out_than_came_in(client, db, user, headers):
    """Last month's salary can still arrive at a bank this month."""
    add_transaction(db, user, type="salary_in", amount=100)
    add_transaction(db, user, amount=250)

    found = get(client, headers, "/dashboard")
    assert found["allocated"]["percent_of_salary"] == 250
    assert found["remaining"] == {"amount": 0, "percent": 0}


def test_a_waiting_salary_is_available(client, db, user, headers, provider):
    salary(db, provider, user, split=False)

    found = get(client, headers, "/dashboard")
    assert found["next_split"]["funds"] == "available"


def test_months_are_lagos_months(client, db, user, headers):
    # Half past midnight on 1 January in Lagos.
    when = datetime(2025, 12, 31, 23, 30, tzinfo=UTC)
    add_transaction(
        db, user, type="salary_in", created_at=when, completed_at=when
    )
    add_transaction(db, user, amount=70, created_at=when, completed_at=when)

    def received(first, last):
        return get(
            client, headers, "/dashboard", **{"from": first, "to": last}
        )["salary_received"]

    assert received("2025-12-01", "2025-12-31") == 0
    assert received("2026-01-01", "2026-01-01") == 100

    months = get(
        client, headers, "/dashboard/cash-flow",
        **{"from": "2025-11", "to": "2026-02"},
    )
    assert months == [
        {"month": "2025-11", "to_wallets": 0, "to_beneficiaries": 0},
        {"month": "2025-12", "to_wallets": 0, "to_beneficiaries": 0},
        {"month": "2026-01", "to_wallets": 70, "to_beneficiaries": 0},
        {"month": "2026-02", "to_wallets": 0, "to_beneficiaries": 0},
    ]


def test_the_chart_only_counts_money_that_arrived(client, db, user, headers):
    when = datetime(2026, 5, 10, tzinfo=UTC)
    for changes in (
        {"amount": 1},
        {"amount": 2},
        {"amount": 10, "type": "beneficiary_transfer"},
        {"amount": 100, "type": "beneficiary_transfer", "status": "failed"},
        {"amount": 1_000, "type": "salary_in"},
        {"amount": 10_000, "type": "wallet_to_salary"},
    ):
        add_transaction(db, user, completed_at=when, **changes)
    add_transaction(db, create_user(db), completed_at=when, amount=5)

    assert get(
        client, headers, "/dashboard/cash-flow",
        **{"from": "2026-05", "to": "2026-05"},
    ) == [{"month": "2026-05", "to_wallets": 3, "to_beneficiaries": 10}]


@pytest.mark.parametrize(
    "path",
    [
        "/dashboard?from=2026-02-01",
        "/dashboard?from=2026-02-02&to=2026-02-01",
        "/dashboard?from=0001-01-01&to=2026-02-01",
        "/dashboard?from=2026-02-01&to=9999-12-31",
        "/dashboard/cash-flow",
        "/dashboard/cash-flow?from=2026-13&to=2027-01",
        "/dashboard/cash-flow?from=2026-02&to=2026-01",
        "/dashboard/cash-flow?from=2024-01&to=2026-01",
        "/transactions?from=2026-02-02&to=2026-02-01",
        "/transactions?to=9999-12-31",
        "/transactions?q=a",
        "/transactions?q=%20a%20",
        "/transactions?type=gift",
        "/transactions?status=lost",
        "/transactions?page=0",
        "/statements?from=2026-01-01",
        "/statements?from=2026-01-02&to=2026-01-01",
        "/statements?from=2026-01-01&to=2027-01-02",
        "/statements?from=0001-01-01&to=0001-01-02",
        "/statements?from=2026-01-01&to=2026-01-31&format=xls",
    ],
)
def test_questions_that_make_no_sense(client, headers, path):
    assert client.get(A + path, headers=headers).status_code == 422


def test_twenty_four_months_and_leap_years_fit(client, headers):
    assert len(
        get(
            client, headers, "/dashboard/cash-flow",
            **{"from": "2024-02", "to": "2026-01"},
        )
    ) == 24
    for first, last in (
        ("2026-01-01", "2026-12-31"),
        ("2028-01-01", "2028-12-31"),
        ("2100-12-01", "2100-12-31"),
    ):
        response = client.get(
            f"{A}/statements?from={first}&to={last}", headers=headers
        )
        assert response.status_code == 200


def test_the_dashboard_asks_the_database_ten_times_at_most(
    db, user, provider
):
    for number in range(8):
        add_rule(db, user, add_wallet(db, user, f"W{number}"), amount=1_000)
    salary(db, provider, user)
    queries = []

    def count(conn, cursor, statement, *_):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        with TestingSessionLocal() as fresh:
            found = dashboard_service.get_dashboard(fresh, user, None, None)
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert found.wallets.count == 8
    assert len(found.wallets.items) == 3
    assert len(queries) <= 10


# --------------------------------------------------
# HISTORY
# --------------------------------------------------

@pytest.fixture
def history(client, db, user, headers, provider):
    """A salary split three ways, and a move back from the wallet."""
    failing = add_beneficiary(db, user, "Closed")
    failing.account_number = FAILING_ACCOUNT
    rent, mum = add_wallet(db, user), add_beneficiary(db, user)
    add_rule(db, user, rent, amount=300_000)
    add_rule(db, user, mum, amount=200_000)
    add_rule(db, user, failing, amount=100_000)
    payin = salary(db, provider, user)
    send_transfers()
    wallet_service.move_to_salary(
        db, user, rent.id, 50_000, uuid4().hex, ClientInfo()
    )
    # Somebody else's, which must never show up.
    other = create_user(db)
    add_transaction(
        db, other, wallet_id=add_wallet(db, other).id, description="Rent"
    )
    return {"rent": rent, "mum": mum, "payin": payin, "other": other}


def test_filters(client, db, headers, history):
    def types(**params):
        return sorted(
            item["type"]
            for item in get(client, headers, "/transactions", **params)["items"]
        )

    transfer, allocation = "beneficiary_transfer", "wallet_allocation"
    today = str(lagos_today())
    tomorrow = str(lagos_today() + timedelta(days=1))

    assert types() == [
        transfer, transfer, "salary_in", allocation, "wallet_to_salary",
    ]
    assert types(destination="wallet") == [allocation, "wallet_to_salary"]
    assert types(destination="beneficiary") == [transfer, transfer]
    assert types(type="salary_in") == ["salary_in"]
    assert types(type=["salary_in", allocation]) == ["salary_in", allocation]
    assert types(status="failed") == [transfer]
    assert types(status=["failed", "success"], destination="beneficiary") == [
        transfer, transfer,
    ]
    assert types(wallet_id=history["rent"].id, type=allocation) == [allocation]
    assert types(beneficiary_id=history["mum"].id) == [transfer]
    assert types(
        beneficiary_id=history["mum"].id, wallet_id=history["rent"].id
    ) == []
    assert types(**{"from": today, "to": today}, type="salary_in") == [
        "salary_in"
    ]
    assert types(**{"from": tomorrow}) == []
    assert types(q="rent") == [allocation, "wallet_to_salary"]
    assert types(q=history["payin"].reference.upper()) == ["salary_in"]
    assert types(q="") == types()


def test_another_users_wallet_is_an_empty_list(client, db, headers, history):
    theirs = db.scalar(
        select(Transaction).where(Transaction.user_id == history["other"].id)
    )
    found = get(client, headers, "/transactions", wallet_id=theirs.wallet_id)
    assert found["items"] == []

    for path in ("", "/receipt"):
        response = client.get(
            f"{A}/transactions/{theirs.id}{path}", headers=headers
        )
        assert response.status_code == 404
        assert error_code(response) == "transaction_not_found"


def test_searching_for_a_percent_sign(client, db, user, headers):
    add_transaction(db, user, description="Rent")
    add_transaction(db, user, description="Save 50%_now")

    def found(text):
        return [
            item["description"]
            for item in get(client, headers, "/transactions", q=text)["items"]
        ]

    assert found("%%") == found("__") == []
    assert found("%_") == ["Save 50%_now"]


def test_every_row_appears_once(client, db, user, headers):
    when = datetime.now(UTC)
    ids = {
        str(add_transaction(db, user, created_at=when).id) for _ in range(45)
    }
    pages = [
        get(client, headers, "/transactions", page=page) for page in (1, 2, 3)
    ]
    seen = [item["id"] for page in pages for item in page["items"]]

    # Same time, so the id decides. Without that, a row could show up on
    # two pages and another on none.
    assert seen == sorted(ids, reverse=True)
    assert pages[0]["total"] == 45


def test_days_are_lagos_days(client, db, user, headers):
    row = add_transaction(
        db, user, created_at=lagos_midnight(date(2026, 3, 2))
    )

    def on(day):
        return get(
            client, headers, "/transactions", **{"from": day, "to": day}
        )["total"]

    assert (on("2026-03-01"), on("2026-03-02")) == (0, 1)
    row.created_at -= timedelta(microseconds=1)
    db.commit()
    assert (on("2026-03-01"), on("2026-03-02")) == (1, 0)


def test_one_transaction(client, db, user, headers, history):
    split_id = get(client, headers, "/splits")["items"][0]["id"]

    def detail(**where):
        row = rows_of(db, user, **where)[0]
        return get(client, headers, f"/transactions/{row.id}")

    found = detail(type="salary_in")
    assert found["direction"] == "in"
    assert found["destination_type"] == "salary"
    assert found["split_id"] == split_id
    assert found["rule_name"] is None
    assert found["provider_reference"].startswith("fake_")
    assert found["receipt_available"] is True

    found = detail(type="wallet_allocation")
    assert (found["direction"], found["destination_type"]) == (
        "internal", "wallet",
    )
    assert (found["split_id"], found["rule_name"]) == (split_id, "Rent")

    found = detail(status="failed")
    assert (found["direction"], found["destination_type"]) == (
        "out", "beneficiary",
    )
    assert found["failure_reason"] == "not_paid_by_bank"
    assert found["receipt_available"] is False
    # Paystack's own words and codes stay inside.
    assert "TRF_" not in str(found)
    assert "RCP_" not in str(found)

    found = detail(type="wallet_to_salary")
    assert (found["direction"], found["split_id"]) == ("internal", None)

    found = detail(beneficiary_id=history["mum"].id)
    assert found["status"] == "success"
    assert found["provider_reference"] is None
    assert found["receipt_available"] is True
    assert "TRF_" not in str(found)
    assert "RCP_" not in str(found)


# --------------------------------------------------
# RECEIPTS
# --------------------------------------------------

@pytest.fixture
def printed(monkeypatch):
    """What the receipt says, without having to read a PDF."""
    seen = []
    real = documents.receipt_pdf

    def print_it(**kwargs):
        seen.append(dict(kwargs["rows"], Amount=kwargs["amount"]))
        return real(**kwargs)

    monkeypatch.setattr(transaction_service, "receipt_pdf", print_it)
    return seen


def test_a_receipt(client, db, user, headers, history, printed):
    row = rows_of(db, user, beneficiary_id=history["mum"].id)[0]
    when = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    move_in_time(db, row, when, kind="settle")

    response = client.get(
        f"{A}/transactions/{row.id}/receipt", headers=headers
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="paysplit-receipt-{row.reference}.pdf"'
    )
    assert response.content.startswith(b"%PDF")
    assert printed == [
        {
            "Status": "Successful",
            "Type": "Bank transfer",
            "Date": "1 January 2027, 00:30 (Lagos time)",
            "From": "Paul Clarke",
            "To": "FUNKE ADEBAYO",
            "Bank": "Zenith Bank",
            "Account number": "******" + history["mum"].account_number[-4:],
            "Fee": "₦0.00",
            "Reference": row.reference,
            "Amount": 200_000,
        }
    ]


def test_a_receipt_shows_where_the_money_went(
    client, db, user, headers, history, printed
):
    """Mum changes banks later. The old receipt must not change."""
    mum = history["mum"]
    paid_to = mum.account_number[-4:]
    row = rows_of(db, user, beneficiary_id=mum.id)[0]
    mum.account_number, mum.bank_name = "9999999999", "Another Bank"
    mum.account_name = "SOMEONE ELSE"
    db.commit()

    client.get(f"{A}/transactions/{row.id}/receipt", headers=headers)
    assert printed[0]["To"] == "FUNKE ADEBAYO"
    assert printed[0]["Bank"] == "Zenith Bank"
    assert printed[0]["Account number"] == f"******{paid_to}"

    # Sent before we kept the account: leave it out, don't guess.
    db.execute(
        update(Transfer)
        .where(Transfer.transaction_id == row.id)
        .values(account_last4=None)
    )
    db.commit()
    client.get(f"{A}/transactions/{row.id}/receipt", headers=headers)
    assert printed[1]["To"] == "Mum"
    assert "Bank" not in printed[1]


def test_receipts_for_the_other_types(
    client, db, user, headers, history, printed
):
    for type_ in ("salary_in", "wallet_allocation", "wallet_to_salary"):
        row = rows_of(db, user, type=type_)[0]
        response = client.get(
            f"{A}/transactions/{row.id}/receipt", headers=headers
        )
        assert response.status_code == 200

    assert [(r["From"], r["To"]) for r in printed] == [
        ("Employer", "Paul Clarke, salary account"),
        ("Salary account", "Rent"),
        ("Rent", "Salary account"),
    ]


@pytest.mark.parametrize(
    "status", ["pending", "retrying", "failed", "reversed"]
)
def test_no_receipt_unless_it_worked(client, db, user, headers, status):
    row = add_transaction(db, user, status=status)
    response = client.get(
        f"{A}/transactions/{row.id}/receipt", headers=headers
    )
    assert response.status_code == 409
    assert error_code(response) == "receipt_not_available"


# --------------------------------------------------
# STATEMENTS
# --------------------------------------------------

def read_csv(response):
    assert response.status_code == 200, response.text
    text = response.content.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def kobo(text):
    return int(text.replace(".", "")) if text else 0


def test_a_statement_adds_up(client, db, user, headers, history):
    today = lagos_today()
    response = client.get(
        f"{A}/statements?from={today}&to={today}", headers=headers
    )
    first, *lines, last = read_csv(response)

    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"] == (
        "attachment; filename="
        f'"paysplit-statement-{today}-to-{today}.csv"'
    )
    assert (first["Type"], first["Balance"]) == ("Opening balance", "0.00")
    assert sorted(line["Type"] for line in lines) == [
        "Bank transfer",
        "Bank transfer",
        "From wallet",
        "Salary",
        "To wallet",
        # The failed one shows twice: out, and back in.
        "Transfer not sent, money returned",
    ]

    balance = 0
    for line in lines:
        assert bool(line["Money in"]) != bool(line["Money out"])
        balance += kobo(line["Money in"]) - kobo(line["Money out"])
        assert kobo(line["Balance"]) == balance

    db.rollback()
    ledger = get_user_balances(db, user).salary
    assert kobo(last["Balance"]) == balance == ledger == 550_000


def test_one_month_starts_where_the_last_one_ended(
    client, db, user, headers, provider
):
    add_rule(db, user, add_wallet(db, user), bp=3_000)
    # The last moment of November, and the first of December, in Lagos.
    midnight = lagos_midnight(date(2026, 12, 1))
    november, december = (
        salary(db, provider, user, amount) for amount in (1_000, 5_000)
    )
    for payin, when in (
        (november, midnight - timedelta(microseconds=1)),
        (december, midnight),
    ):
        move_in_time(db, payin, when)
    small, large = rows_of(db, user, type="wallet_allocation")
    move_in_time(db, small, midnight - timedelta(microseconds=1))
    move_in_time(db, large, midnight)

    def ends(first, last):
        rows = read_csv(
            client.get(
                f"{A}/statements?from={first}&to={last}", headers=headers
            )
        )
        return kobo(rows[0]["Balance"]), kobo(rows[-1]["Balance"]), len(rows)

    assert ends("2026-11-01", "2026-11-30") == (0, 700, 4)
    assert ends("2026-12-01", "2026-12-31") == (700, 4_200, 4)
    assert ends("2027-01-01", "2027-01-31") == (4_200, 4_200, 2)


def test_money_sent_back_by_the_bank(client, db, user, headers, provider):
    add_rule(db, user, add_beneficiary(db, user), amount=200_000)
    salary(db, provider, user)
    send_transfers()
    row = rows_of(db, user, type="beneficiary_transfer")[0]
    provider.transfers[row.reference].status = "reversed"
    payouts.check_transfer(db, row.reference)

    today = lagos_today()
    *_, line, last = read_csv(
        client.get(f"{A}/statements?from={today}&to={today}", headers=headers)
    )
    assert line["Type"] == "Transfer sent back by the bank"
    assert line["Money in"] == "2000.00"
    assert kobo(last["Balance"]) == SALARY


def test_the_same_statement_twice(db, user, provider):
    for number in range(12):
        add_rule(db, user, add_wallet(db, user, f"W{number}"), amount=10)
    salary(db, provider, user)
    today = lagos_today()

    first = statement_service.build_statement(db, user, today, today)
    again = statement_service.build_statement(db, user, today, today)
    assert first == again

    ids = db.scalars(
        select(LedgerJournal.id)
        .join(Transaction, Transaction.id == LedgerJournal.transaction_id)
        .where(Transaction.user_id == user.id)
        .order_by(LedgerJournal.created_at, LedgerJournal.id)
    ).all()
    by_journal = {
        row.id: row.transaction_id for row in db.scalars(
            select(LedgerJournal).where(LedgerJournal.id.in_(ids))
        )
    }
    references = dict(
        db.execute(
            select(Transaction.id, Transaction.reference).where(
                Transaction.user_id == user.id
            )
        ).all()
    )
    assert [line.reference for line in first.lines] == [
        references[by_journal[id_]] for id_ in ids
    ]


@pytest.mark.parametrize(
    "name", ["=1+1", "+1", "-1", "@SUM(A1)", "=HYPERLINK(\"http://x\")"]
)
def test_names_never_become_formulas(
    client, db, user, headers, provider, name
):
    add_rule(db, user, add_wallet(db, user, name), amount=10)
    salary(db, provider, user)
    today = lagos_today()
    rows = read_csv(
        client.get(f"{A}/statements?from={today}&to={today}", headers=headers)
    )
    assert [r["Name"] for r in rows if r["Type"] == "To wallet"] == [
        "'" + name
    ]


def test_formulas_can_also_start_with_a_control_character():
    assert documents.safe_cell("\t=1") == "'\t=1"
    assert documents.safe_cell("\r=1") == "'\r=1"
    assert documents.safe_cell("Rent = 1") == "Rent = 1"


def test_a_pdf_statement(client, headers, history):
    today = lagos_today()
    response = client.get(
        f"{A}/statements?from={today}&to={today}&format=pdf", headers=headers
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")


def test_twenty_statements_an_hour(client, headers, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", True)
    url = f"{A}/statements?from=2026-01-01&to=2026-01-31"
    codes = [client.get(url, headers=headers).status_code for _ in range(21)]
    assert codes == [200] * 20 + [429]


# --------------------------------------------------
# FILES
# --------------------------------------------------

@pytest.mark.parametrize(
    ("kobo", "text"),
    [
        (0, "₦0.00"),
        (5, "₦0.05"),
        (85_000_050, "₦850,000.50"),
        # A float would lose the last kobo here.
        (900_719_925_474_099_301, "₦9,007,199,254,740,993.01"),
    ],
)
def test_format_naira(kobo, text):
    assert documents.format_naira(kobo) == text


def test_the_fonts_know_our_letters():
    for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
        letters = TTFont(documents.FONTS / name).getBestCmap()
        assert all(ord(letter) in letters for letter in "₦ỌọṢṣẸẹáàéèńǹ")


def test_nigerian_names_print(caplog):
    """The library only warns when it can't draw a letter."""
    # As some phones send it: S, then a dot, then an accent.
    apart = "O\u0323la\u0301s\u0323ade\u0301"
    file = documents.receipt_pdf(
        reference="pay-1",
        amount=85_000_050,
        rows=[("To", "Ọláṣadé"), ("From", apart)],
    )
    assert file.content.startswith(b"%PDF")
    assert "missing" not in caplog.text
    assert documents.one_piece(apart) == "Ọláṣadé"


def test_a_long_statement_has_many_pages():
    line = documents.StatementLine(
        when=datetime(2026, 12, 1, tzinfo=UTC),
        reference="pay-1",
        type="To wallet",
        name="Rent",
        change=-100,
        balance=100,
    )
    file = documents.statement_pdf(
        documents.Statement(
            owner="Paul Clarke",
            first=date(2026, 12, 1),
            last=date(2026, 12, 31),
            opening=10_100,
            closing=100,
            lines=[line] * 100,
        )
    )
    assert file.content.count(b"/Type /Page\n") > 3
