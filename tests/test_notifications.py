"""Notifications, preferences, scheduled messages and the name lock."""

import threading
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, update

import app.services.collection_account as collection_account_service
import app.services.salary as salary_service
from app import worker
from app.core.clock import LAGOS, lagos_midnight
from app.core.config import settings
from app.integrations.kyc.fake import FakeKycProvider
from app.integrations.payments.base import PaymentProviderError
from app.integrations.payments.fake import (
    FAILING_ACCOUNT,
    FakePaymentProvider,
)
from app.models.job_run import JobRun
from app.models.kyc_verification import KycVerification
from app.models.notification import Notification, NotificationPreference
from app.models.salary import SalaryProfile
from app.models.split import SplitExecution
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.models.user import User
from app.services import auth, notifications, payouts, scheduled_messages
from app.services import kyc as kyc_service
from app.services import splits as split_service
from app.services.dashboard import get_dashboard
from app.services.ledger import check_ledger, get_user_balances
from app.services.notifications import notify
from app.services.payday import expected_salary
from tests.conftest import TestingSessionLocal
from tests.helpers import (
    PASSWORD,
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
    db.execute(delete(JobRun))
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


def saved(db, user, type_=None):
    """This user's messages, oldest first. Also the hidden ones."""
    db.rollback()
    query = (
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at)
        .execution_options(populate_existing=True)
    )
    if type_:
        query = query.where(Notification.type == type_)
    return db.scalars(query).all()


def types(db, user):
    return sorted(row.type for row in saved(db, user))


def subjects(outbox, user):
    return [mail["subject"] for mail in outbox if mail["to"] == user.email]


def turn_off(db, user, type_, *channels):
    for channel in channels:
        db.add(
            NotificationPreference(
                user_id=user.id, type=type_, channel=channel, enabled=False
            )
        )
    db.commit()


def error_code(response):
    return response.json()["error"]["code"]


def say(db, user, event=None, type_="split_completed", **changes):
    email = notify(
        db,
        user,
        type_,
        event or uuid4(),
        **{"title": "Title", "body": "Body", **changes},
    )
    db.commit()
    return email


# --------------------------------------------------
# MONEY
# --------------------------------------------------

def test_the_same_salary_five_times(
    client, db, user, provider, outbox, monkeypatch
):
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_1")
    reference = pay(db, provider, user, 85_000_050)
    body = webhook_body(reference)

    for _ in range(5):
        response = client.post(
            f"{A}/webhooks/paystack",
            content=body,
            headers=old_header(body, "sk_test_1"),
        )
        assert response.status_code == 200

    row, = saved(db, user)
    transaction = db.get(Transaction, row.link_id)
    assert (row.type, row.link_type) == ("salary_received", "transaction")
    assert row.body == (
        "₦850,000.50 from your employer is in your salary account."
    )
    assert row.in_app
    assert row.read_at is None
    assert subjects(outbox, user) == ["Your salary arrived"]
    assert transaction.reference in outbox[-1]["text"]


def test_a_split_with_every_kind_of_result(
    db, user, provider, outbox
):
    failing = add_beneficiary(db, user, "Closed")
    failing.account_number = FAILING_ACCOUNT
    db.commit()
    mum = add_beneficiary(db, user, "Mum")
    add_rule(db, user, add_wallet(db, user), amount=100_000, priority=1)
    add_rule(db, user, mum, amount=200_000, priority=2)
    add_rule(db, user, failing, amount=300_000, priority=3)
    add_rule(
        db, user, add_wallet(db, user, "Car"), amount=900_000, priority=4
    )
    salary(db, provider, user)

    # Mum's money is still on its way, so the split isn't finished.
    assert types(db, user) == ["salary_received"]

    send_transfers()

    assert types(db, user) == [
        "salary_received",
        "split_completed",
        "transfer_failed",
        "transfer_receipt",
    ]
    split, = saved(db, user, "split_completed")
    assert split.title == "Part of your salary was split"
    assert split.body == (
        "2 of 4 rules done. Closed wasn't paid."
        " Car was skipped: not enough money."
    )
    execution = db.get(SplitExecution, split.link_id)
    assert split.link_type == "split"
    assert execution.user_id == user.id

    failed, = saved(db, user, "transfer_failed")
    assert failed.title == "A transfer didn't go through"
    assert failed.body.startswith("₦3,000.00 to Closed wasn't paid.")

    # The receipt is only an email. The split is only in the app.
    receipt, = saved(db, user, "transfer_receipt")
    assert not receipt.in_app
    assert sorted(subjects(outbox, user)) == [
        "A transfer didn't go through",
        "Your salary arrived",
        "Your transfer arrived",
    ]


def test_a_split_with_only_wallets(db, user, provider):
    add_rule(db, user, add_wallet(db, user), amount=100)
    salary(db, provider, user)

    split, = saved(db, user, "split_completed")
    assert split.title == "Your salary was split"
    assert split.body == "1 of 1 rule done."


def test_a_split_that_did_nothing(db, user, provider):
    add_rule(db, user, add_wallet(db, user), amount=SALARY + 1)
    salary(db, provider, user)

    split, = saved(db, user, "split_completed")
    assert split.title == "Your salary wasn't split"
    assert split.body.startswith("0 of 1 rule done.")


def test_a_receipt_email_hides_the_account_number(
    db, user, provider, outbox
):
    mum = add_beneficiary(db, user)
    add_rule(db, user, mum, amount=200_000)
    salary(db, provider, user)
    send_transfers()

    mail = next(m for m in outbox if m["subject"] == "Your transfer arrived")
    assert "₦2,000.00 was paid to Mum." in mail["text"]
    assert f"Zenith Bank, ******{mum.account_number[-4:]}" in mail["text"]
    for part in ("text", "html"):
        assert mum.account_number not in mail[part]


def test_a_transfer_that_was_sent_back(db, user, provider, outbox):
    add_rule(db, user, add_beneficiary(db, user), amount=200_000)
    salary(db, provider, user)
    send_transfers()
    reference = next(iter(provider.transfers))
    provider.transfers[reference].status = "reversed"
    for _ in range(2):
        payouts.check_transfer(db, reference)

    failed, = saved(db, user, "transfer_failed")
    assert failed.title == "The bank sent a transfer back"
    assert subjects(outbox, user).count("The bank sent a transfer back") == 1
    # The split was already announced.
    assert len(saved(db, user, "split_completed")) == 1


def test_a_delay_is_announced_once(db, user, provider, monkeypatch, outbox):
    add_rule(db, user, add_beneficiary(db, user), amount=200_000)
    salary(db, provider, user)

    def down(**_):
        raise PaymentProviderError("down")

    monkeypatch.setattr(provider, "send_transfer", down)
    monkeypatch.setattr(provider, "get_transfer", lambda _: None)
    for _ in range(3):
        db.execute(
            update(Transfer)
            .where(Transfer.next_attempt_at.is_not(None))
            .values(next_attempt_at=datetime.now(UTC))
        )
        db.commit()
        send_transfers()

    assert len(saved(db, user, "transfer_delayed")) == 1
    assert subjects(outbox, user) == ["Your salary arrived"]


# --------------------------------------------------
# A MESSAGE CAN NEVER STOP MONEY
# --------------------------------------------------

def test_the_email_server_is_down(db, user, provider, monkeypatch):
    def down(**_):
        raise OSError("no email server")

    monkeypatch.setattr(auth, "send_email", down)
    add_rule(db, user, add_wallet(db, user), amount=100_000)
    add_rule(db, user, add_beneficiary(db, user), amount=200_000)
    salary(db, provider, user)
    send_transfers()

    execution = db.scalar(
        select(SplitExecution).where(SplitExecution.user_id == user.id)
    )
    db.refresh(execution)
    assert execution.status == "successful"
    assert get_user_balances(db, user).salary == 700_000


def test_emails_are_sent_after_the_commit(db, user, provider, monkeypatch):
    """Another connection already sees the money when the email goes out."""
    seen = []

    def look(**email):
        with TestingSessionLocal() as other:
            seen.append(
                (
                    email["subject"],
                    other.scalar(
                        select(func.count(Notification.id)).where(
                            Notification.user_id == user.id
                        )
                    ),
                )
            )

    monkeypatch.setattr(auth, "send_email", look)
    add_rule(db, user, add_beneficiary(db, user), amount=200_000)
    salary(db, provider, user)
    send_transfers()

    # The transfer also finished the split, so three rows by then.
    assert seen == [("Your salary arrived", 1), ("Your transfer arrived", 3)]


def test_a_repeated_event_keeps_the_money_movement(db, user):
    """The key exists already. Whatever we were saving must still be saved."""
    assert say(db, user, "same", type_="salary_received") is not None

    wallet = add_wallet(db, user)
    wallet.name = "Changed in the same transaction"
    assert say(db, user, "same", type_="salary_received") is None

    db.refresh(wallet)
    assert wallet.name == "Changed in the same transaction"
    assert len(saved(db, user)) == 1


def test_very_long_names_still_split(db, user, provider):
    for number in range(1, 9):
        wallet = add_wallet(db, user, f"{number}" + "W" * 59)
        add_rule(db, user, wallet, amount=SALARY + 1, priority=number)
    salary(db, provider, user)

    split, = saved(db, user, "split_completed")
    assert len(split.body) == 300
    assert split.body.endswith("…")


def test_the_same_event_at_the_same_moment(db, user):
    event = uuid4()

    def tell(session):
        return say(session, user, event, type_="salary_received")

    emails = at_the_same_moment(tell, tell, tell)
    assert sum(email is not None for email in emails) == 1
    assert len(saved(db, user)) == 1


def test_names_are_escaped(db, user, provider, outbox):
    evil = '<b onclick="x">Mum</b>'
    add_rule(db, user, add_beneficiary(db, user, evil), amount=200_000)
    salary(db, provider, user)
    send_transfers()

    mail = next(m for m in outbox if m["subject"] == "Your transfer arrived")
    assert "<b" not in mail["html"]
    assert "&lt;b onclick=&quot;x&quot;&gt;Mum&lt;/b&gt;" in mail["html"]
    # Plain text stays as it was typed.
    assert evil in mail["text"]


# --------------------------------------------------
# THE LIST
# --------------------------------------------------

def test_everything_needs_a_login(client):
    for method, path in (
        ("GET", "/notifications"),
        ("POST", "/notifications/read-all"),
        ("POST", f"/notifications/{uuid4()}/read"),
        ("GET", "/notification-preferences"),
        ("PUT", "/notification-preferences"),
        ("PATCH", "/profile"),
    ):
        assert client.request(method, A + path).status_code == 401


def test_reading(client, db, user, headers):
    for number in range(3):
        say(db, user, title=f"T{number}")
    # Only for the email, so never in the list.
    say(db, user, type_="transfer_receipt")
    say(db, create_user(db))

    def show(query=""):
        found = client.get(f"{A}/notifications{query}", headers=headers)
        assert found.status_code == 200
        return found.json()

    found = show()
    assert [item["title"] for item in found["items"]] == ["T2", "T1", "T0"]
    assert (found["total"], found["unread_count"]) == (3, 3)
    assert "event_key" not in found["items"][0]

    first = found["items"][0]["id"]
    for _ in range(2):
        response = client.post(
            f"{A}/notifications/{first}/read", headers=headers
        )
        assert response.status_code == 204

    found = show("?unread=true")
    assert [item["title"] for item in found["items"]] == ["T1", "T0"]
    assert (found["total"], found["unread_count"]) == (2, 2)
    assert show()["total"] == 3

    assert (
        client.post(
            f"{A}/notifications/read-all", headers=headers
        ).status_code
        == 204
    )
    assert show("?unread=true")["items"] == []
    assert show()["unread_count"] == 0


def test_reading_twice_keeps_the_first_time(client, db, user, headers):
    say(db, user)
    row, = saved(db, user)
    url = f"{A}/notifications/{row.id}/read"

    client.post(url, headers=headers)
    first = saved(db, user)[0].read_at
    client.post(url, headers=headers)
    client.post(f"{A}/notifications/read-all", headers=headers)

    assert first is not None
    assert saved(db, user)[0].read_at == first


def test_other_peoples_and_hidden_messages(client, db, user, headers):
    other = create_user(db)
    say(db, other)
    say(db, user, type_="transfer_receipt")

    for row in (*saved(db, other), *saved(db, user)):
        response = client.post(
            f"{A}/notifications/{row.id}/read", headers=headers
        )
        assert response.status_code == 404
        assert error_code(response) == "notification_not_found"

    client.post(f"{A}/notifications/read-all", headers=headers)
    assert saved(db, other)[0].read_at is None


def test_every_message_appears_once(client, db, user, headers):
    """Saved together, so all with the same time."""
    for number in range(45):
        notify(db, user, "split_completed", uuid4(), f"T{number}", "Body")
    db.commit()

    seen = [
        item["id"]
        for page in (1, 2, 3)
        for item in client.get(
            f"{A}/notifications?page={page}", headers=headers
        ).json()["items"]
    ]
    assert seen == sorted((str(r.id) for r in saved(db, user)), reverse=True)


# --------------------------------------------------
# PREFERENCES
# --------------------------------------------------

def put(client, headers, *items):
    return client.put(
        f"{A}/notification-preferences",
        headers=headers,
        json={"items": list(items)},
    )


def by_type(response):
    return {item["type"]: item for item in response.json()["items"]}


def test_everything_is_on_at_first(client, headers):
    response = client.get(f"{A}/notification-preferences", headers=headers)
    found = by_type(response)

    assert response.json()["channels"] == {
        "in_app": True, "email": True, "push": False, "sms": False,
    }
    assert len(found) == 9
    assert found["salary_received"] == {
        "type": "salary_received",
        "in_app": True,
        "email": True,
        "required": False,
    }
    # Null means: we never send this one there.
    assert found["transfer_receipt"]["in_app"] is None
    assert found["split_completed"]["email"] is None
    assert {t for t, item in found.items() if item["required"]} == {
        "transfer_failed", "security_alert", "verification_result",
    }


def test_turning_off_and_on(client, db, user, headers):
    off = {"type": "salary_received", "email": False}
    found = by_type(put(client, headers, off))
    assert found["salary_received"]["email"] is False
    assert found["salary_received"]["in_app"] is True

    # Only what the user changed is saved.
    rows = db.scalars(
        select(NotificationPreference).where(
            NotificationPreference.user_id == user.id
        )
    ).all()
    assert [(r.type, r.channel) for r in rows] == [
        ("salary_received", "email")
    ]

    on = {"type": "salary_received", "email": True}
    assert by_type(put(client, headers, on))["salary_received"]["email"]


def test_the_email_is_off(db, user, provider, outbox):
    turn_off(db, user, "salary_received", "email")
    salary(db, provider, user, split=False)

    row, = saved(db, user)
    assert row.in_app
    assert subjects(outbox, user) == []


def test_the_app_is_off(client, db, user, headers, provider, outbox):
    turn_off(db, user, "salary_received", "in_app")
    salary(db, provider, user, split=False)

    # The row still remembers the event.
    row, = saved(db, user)
    assert not row.in_app
    assert subjects(outbox, user) == ["Your salary arrived"]
    found = client.get(f"{A}/notifications", headers=headers).json()
    assert (found["items"], found["unread_count"]) == ([], 0)


def test_my_choice_is_only_mine(db, user, provider, outbox):
    turn_off(db, create_user(db), "salary_received", "email", "in_app")
    salary(db, provider, user, split=False)
    assert subjects(outbox, user) == ["Your salary arrived"]


def test_required_messages_ignore_saved_rows(db, user):
    """A type may become required later, after someone turned it off."""
    turn_off(db, user, "transfer_failed", "email", "in_app")
    assert say(db, user, type_="transfer_failed") is not None
    assert saved(db, user)[0].in_app


@pytest.mark.parametrize(
    ("items", "code"),
    [
        (
            [{"type": "transfer_failed", "email": False}],
            "preference_required",
        ),
        (
            [{"type": "split_completed", "email": False}],
            "channel_unavailable",
        ),
        (
            [{"type": "transfer_receipt", "in_app": True}],
            "channel_unavailable",
        ),
        ([{"type": "salary_received", "push": True}], "validation_error"),
        ([{"type": "gift", "email": False}], "validation_error"),
        (
            [
                {"type": "salary_received", "email": True},
                {"type": "salary_received", "email": False},
            ],
            "validation_error",
        ),
        ([], "validation_error"),
    ],
)
def test_choices_we_refuse(client, headers, items, code):
    response = put(client, headers, *items)
    assert response.status_code == 422
    assert error_code(response) == code


def test_all_changes_or_none(client, headers):
    response = put(
        client,
        headers,
        {"type": "salary_received", "email": False},
        {"type": "transfer_failed", "email": False},
    )
    assert response.status_code == 422

    found = by_type(
        client.get(f"{A}/notification-preferences", headers=headers)
    )
    assert found["salary_received"]["email"] is True


# --------------------------------------------------
# PAYDAY REMINDER
# --------------------------------------------------

def set_clock(monkeypatch, day, hour=9):
    monkeypatch.setattr(scheduled_messages, "lagos_today", lambda: day)
    monkeypatch.setattr(
        scheduled_messages,
        "lagos_now",
        lambda: datetime(day.year, day.month, day.day, hour, tzinfo=LAGOS),
    )


def run_job(db, job):
    """As if it's due."""
    db.rollback()
    db.execute(delete(JobRun))
    db.commit()
    job(TestingSessionLocal)


def set_payday(db, user, payday, rule_status="active"):
    db.add(
        SalaryProfile(
            user_id=user.id, payday=payday, payday_set_on=date(2026, 1, 1)
        )
    )
    add_rule(db, user, add_wallet(db, user), amount=100, status=rule_status)


@pytest.mark.parametrize(
    ("payday", "today", "told"),
    [
        (28, date(2031, 5, 27), True),
        (28, date(2031, 5, 26), False),
        (28, date(2031, 5, 28), False),
        # The 1st comes after the last day of the month before.
        (1, date(2031, 5, 31), True),
        # Short months.
        (31, date(2031, 4, 29), True),
        (30, date(2031, 2, 27), True),
        (30, date(2031, 5, 30), False),
    ],
)
def test_the_day_before_payday(
    db, user, outbox, monkeypatch, payday, today, told
):
    set_payday(db, user, payday)
    set_clock(monkeypatch, today)

    for _ in range(2):
        run_job(db, scheduled_messages.remind_before_payday)

    assert len(saved(db, user, "upcoming_split")) == told
    assert subjects(outbox, user) == []


def test_both_payday_calculations_agree():
    """The reminder has its own, because it asks the database."""
    day = date(2027, 1, 1)
    # Two years, one of them a leap year.
    while day < date(2029, 1, 1):
        for payday in range(1, 32):
            expected, _ = expected_salary(
                today=day,
                payday=payday,
                set_on=date(2026, 1, 1),
                received_this_month=False,
            )
            assert (payday in scheduled_messages.paid_on(day)) == (
                expected == day
            )
        day += timedelta(days=1)


def test_who_gets_no_reminder(db, monkeypatch):
    today = date(2031, 7, 14)
    set_clock(monkeypatch, today)

    no_rules, paused, early, inactive, unverified = users = [
        create_user(db) for _ in range(5)
    ]
    for user in users:
        set_payday(db, user, 15, "paused" if user is paused else "active")
    db.execute(
        update(KycVerification)
        .where(KycVerification.user_id == unverified.id)
        .values(status="rejected")
    )
    inactive.is_active = False
    db.add(
        Transaction(
            user_id=early.id,
            reference=f"pay-{uuid4().hex[:20]}",
            type="salary_in",
            status="success",
            amount=1,
            completed_at=lagos_midnight(date(2031, 7, 1)),
        )
    )
    db.execute(
        update(SplitRule)
        .where(SplitRule.user_id == no_rules.id)
        .values(deleted_at=datetime.now(UTC))
    )
    db.commit()

    run_job(db, scheduled_messages.remind_before_payday)
    assert [saved(db, user) for user in users] == [[]] * 5


def test_last_months_salary_doesnt_stop_the_reminder(db, user, monkeypatch):
    set_payday(db, user, 1)
    set_clock(monkeypatch, date(2031, 8, 31))
    db.add(
        Transaction(
            user_id=user.id,
            reference=f"pay-{uuid4().hex[:20]}",
            type="salary_in",
            status="success",
            amount=1,
            completed_at=lagos_midnight(date(2031, 8, 1)),
        )
    )
    db.commit()

    run_job(db, scheduled_messages.remind_before_payday)
    row, = saved(db, user)
    assert "1 September 2031" in row.body


def test_nothing_at_night(db, user, monkeypatch):
    set_payday(db, user, 20)
    set_clock(monkeypatch, date(2031, 9, 19), hour=7)
    run_job(db, scheduled_messages.remind_before_payday)
    assert saved(db, user) == []

    set_clock(monkeypatch, date(2031, 9, 19), hour=8)
    run_job(db, scheduled_messages.remind_before_payday)
    assert len(saved(db, user)) == 1


# --------------------------------------------------
# MONTHLY SUMMARY
# --------------------------------------------------

def add_transaction(db, user, when, **changes):
    db.add(
        Transaction(
            user_id=user.id,
            **{
                "reference": f"pay-{uuid4().hex[:20]}",
                "type": "salary_in",
                "status": "success",
                "amount": 100_000,
                "completed_at": when,
                **changes,
            },
        )
    )
    db.commit()


def test_the_monthly_summary(db, user, outbox, monkeypatch):
    first, last = date(2032, 2, 1), date(2032, 2, 29)
    when = lagos_midnight(last) + timedelta(hours=23, minutes=59)
    add_transaction(db, user, when, amount=1_000_000)
    add_transaction(
        db, user, when, type="wallet_allocation", amount=300_000
    )
    add_transaction(
        db, user, when, type="beneficiary_transfer", amount=200_000
    )
    add_transaction(
        db,
        user,
        when,
        type="beneficiary_transfer",
        status="failed",
        amount=50_000,
    )
    # A minute later it's March.
    add_transaction(db, user, when + timedelta(minutes=1), amount=7)

    set_clock(monkeypatch, date(2032, 3, 1))
    for _ in range(2):
        run_job(db, scheduled_messages.send_monthly_summaries)

    assert subjects(outbox, user) == ["Your February 2032 summary"]
    mail = next(m for m in outbox if m["to"] == user.email)
    assert mail["text"].split("\n\n") == [
        "Salary received: ₦10,000.00",
        "To wallets: ₦3,000.00",
        "To beneficiaries: ₦2,000.00",
        "Left over: ₦5,000.00",
        (
            "Transfers that didn't go through: 1."
            " ₦500.00 went back to your salary account."
        ),
    ]

    month = get_dashboard(db, user, first, last)
    assert month.salary_received == 1_000_000
    assert month.remaining.amount == 500_000

    row, = saved(db, user)
    assert not row.in_app


def test_a_late_summary(db, user, outbox, monkeypatch):
    add_transaction(db, user, lagos_midnight(date(2032, 5, 10)))

    # The worker was off all week.
    set_clock(monkeypatch, date(2032, 6, 8))
    run_job(db, scheduled_messages.send_monthly_summaries)
    assert subjects(outbox, user) == []

    set_clock(monkeypatch, date(2032, 6, 7))
    run_job(db, scheduled_messages.send_monthly_summaries)
    assert subjects(outbox, user) == ["Your May 2032 summary"]


def test_who_gets_no_summary(db, outbox, monkeypatch):
    when = lagos_midnight(date(2032, 8, 10))
    # The first one had no money at all that month.
    users = [create_user(db) for _ in range(4)]
    _, only_moved, off, inactive = users
    add_transaction(db, only_moved, when, type="wallet_to_salary")
    for user in (off, inactive):
        add_transaction(db, user, when)
    turn_off(db, off, "monthly_summary", "email")
    inactive.is_active = False
    db.commit()

    set_clock(monkeypatch, date(2032, 9, 1))
    run_job(db, scheduled_messages.send_monthly_summaries)

    assert [subjects(outbox, user) for user in users] == [[]] * 4
    # Remembered, so tomorrow's run skips this user.
    assert [len(saved(db, user)) for user in users] == [0, 0, 1, 0]


def test_a_big_crowd_goes_in_batches(db, outbox, monkeypatch):
    monkeypatch.setattr(scheduled_messages, "MAX_PER_RUN", 2)
    set_clock(monkeypatch, date(2032, 11, 1))
    crowd = [create_user(db) for _ in range(5)]
    for user in crowd:
        add_transaction(db, user, lagos_midnight(date(2032, 10, 10)))

    told = []
    for _ in range(4):
        scheduled_messages.send_monthly_summaries(TestingSessionLocal)
        told.append(sum(len(subjects(outbox, user)) for user in crowd))

    # Then it's done until tomorrow.
    assert told == [2, 4, 5, 5]


def test_one_bad_user_doesnt_stop_the_others(db, outbox, monkeypatch):
    set_clock(monkeypatch, date(2033, 2, 1))
    good, bad = create_user(db), create_user(db)
    for user in (good, bad):
        add_transaction(db, user, lagos_midnight(date(2033, 1, 10)))

    def sometimes(session, user, *period):
        if user.id == bad.id:
            raise RuntimeError("broken")
        return get_dashboard(session, user, *period)

    monkeypatch.setattr(scheduled_messages, "get_dashboard", sometimes)
    scheduled_messages.send_monthly_summaries(TestingSessionLocal)
    assert subjects(outbox, good) == ["Your January 2033 summary"]

    # The run isn't marked as done. The next try is soon.
    db.rollback()
    run = db.get(JobRun, "monthly_summary", populate_existing=True)
    assert run.last_success_at is None
    assert run.next_run_at < datetime.now(UTC) + timedelta(minutes=11)

    monkeypatch.setattr(scheduled_messages, "get_dashboard", get_dashboard)
    run.next_run_at = datetime.now(UTC)
    db.commit()
    scheduled_messages.send_monthly_summaries(TestingSessionLocal)
    assert len(subjects(outbox, good)) == len(subjects(outbox, bad)) == 1


def test_the_worker_runs_both_jobs():
    assert scheduled_messages.remind_before_payday in worker.JOBS
    assert scheduled_messages.send_monthly_summaries in worker.JOBS


# --------------------------------------------------
# PASSWORD AND PROFILE
# --------------------------------------------------

def test_changing_the_password(client, db, user, headers, outbox):
    me = client.get(f"{A}/auth/me", headers=headers).json()
    assert me["password_changed_at"] is None
    assert me["created_at"] is not None

    for old, new in ((PASSWORD, "Another123"), ("Another123", PASSWORD)):
        response = client.post(
            f"{A}/auth/password/change",
            headers=headers,
            json={"current_password": old, "new_password": new},
        )
        assert response.status_code in (200, 204)

    # Both changes are announced, by one email each.
    alerts = saved(db, user, "security_alert")
    assert len(alerts) == 2
    assert "reset your password now" in alerts[0].body
    assert subjects(outbox, user) == ["Your PaySplit password was changed"] * 2
    me = client.get(f"{A}/auth/me", headers=headers).json()
    assert me["password_changed_at"] is not None

    wrong = client.post(
        f"{A}/auth/password/change",
        headers=headers,
        json={"current_password": "Wrong1234", "new_password": "Another123"},
    )
    assert wrong.status_code == 400
    assert len(saved(db, user)) == 2


def test_resetting_the_password(client, db, user, outbox):
    client.post(f"{A}/auth/password/forgot", json={"email": user.email})
    code = next(
        word.strip(".")
        for word in outbox[-1]["text"].split()
        if word.strip(".").isdigit() and len(word.strip(".")) == 6
    )
    response = client.post(
        f"{A}/auth/password/reset",
        json={
            "email": user.email,
            "code": code,
            "new_password": "Another123",
        },
    )
    assert response.status_code in (200, 204)

    assert len(saved(db, user, "security_alert")) == 1
    db.refresh(user)
    assert user.password_changed_at is not None


def set_kyc(db, user, status):
    db.add(
        KycVerification(
            user_id=user.id, status=status, reference=f"psv_{uuid4().hex[:24]}"
        )
    )
    db.commit()


def rename(client, headers, **names):
    return client.patch(f"{A}/profile", headers=headers, json=names)


@pytest.mark.parametrize(
    ("status", "allowed"),
    [
        (None, True),
        ("not_started", True),
        ("in_progress", True),
        ("action_required", True),
        ("pending_review", False),
        ("approved", False),
    ],
)
def test_changing_my_name(client, db, status, allowed):
    user = create_user(db, verified=False)
    if status:
        set_kyc(db, user, status)
    headers = login(client, user)

    response = rename(client, headers, first_name="  Ọláṣadé ")

    db.refresh(user)
    if allowed:
        assert response.status_code == 200
        assert response.json()["first_name"] == "Ọláṣadé"
        assert response.json()["last_name"] == "Clarke"
        assert user.first_name == "Ọláṣadé"
    else:
        assert response.status_code == 409
        assert error_code(response) == "name_locked"
        assert user.first_name == "Paul"
        # Sending the same name back isn't a change.
        assert rename(client, headers, first_name="Paul").status_code == 200


@pytest.mark.parametrize(
    "names",
    [
        {"first_name": ""},
        {"first_name": "   "},
        {"last_name": None},
        {"last_name": "x" * 101},
        {"first_name": "a\x00b"},
    ],
)
def test_bad_names(client, db, names):
    headers = login(client, create_user(db, verified=False))
    assert rename(client, headers, **names).status_code == 422


def test_a_new_name_during_the_check(client, db, monkeypatch):
    """The name changes after KYC loaded the user, before it compares.

    Without the lock, KYC would approve the old name for the new one.
    """
    user = create_user(db, verified=False)
    set_kyc(db, user, "in_progress")
    headers = login(client, user)

    class Slow(FakeKycProvider):
        def get_result(self, reference):
            response = rename(client, headers, first_name="Somebody")
            assert response.status_code == 200
            return self.passed_result(
                str(uuid4().int)[:11], "Paul", "Clarke"
            )

    monkeypatch.setattr(kyc_service, "get_kyc_provider", Slow)
    result = kyc_service.verify_kyc(db, user)

    assert result["status"] == "pending_review"


def test_a_new_name_waits_for_the_decision(client, db, monkeypatch):
    """KYC has compared the name, but hasn't saved its decision yet."""
    user = create_user(db, verified=False)
    set_kyc(db, user, "in_progress")
    headers = login(client, user)
    answers = []
    change = threading.Thread(
        target=lambda: answers.append(
            rename(client, headers, first_name="Somebody")
        )
    )
    real = kyc_service.names_match

    def compare(*names):
        change.start()
        # It must still be waiting for us.
        change.join(timeout=1)
        assert change.is_alive()
        return real(*names)

    fake = FakeKycProvider()
    monkeypatch.setattr(
        fake,
        "get_result",
        lambda _: fake.passed_result(str(uuid4().int)[:11], "Paul", "Clarke"),
    )
    monkeypatch.setattr(kyc_service, "get_kyc_provider", lambda: fake)
    monkeypatch.setattr(kyc_service, "names_match", compare)

    assert kyc_service.verify_kyc(db, user)["status"] == "approved"
    change.join(timeout=20)
    assert error_code(answers[0]) == "name_locked"
    assert db.get(User, user.id, populate_existing=True).first_name == "Paul"


# --------------------------------------------------
# IDENTITY
# --------------------------------------------------

@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_an_admins_decision(db, decision, outbox):
    user, admin = create_user(db, verified=False), create_user(db)
    set_kyc(db, user, "pending_review")

    kyc_service.review_kyc(db, admin, user.id, decision)

    row, = saved(db, user)
    assert row.type == "verification_result"
    assert row.title == (
        "Your identity is verified"
        if decision == "approve"
        else "We couldn't verify your identity"
    )
    # The email it always sent, and no second one.
    assert len(subjects(outbox, user)) == 1
    assert saved(db, admin) == []


def test_an_automatic_decision(db, monkeypatch, outbox):
    user = create_user(db, verified=False)
    set_kyc(db, user, "in_progress")
    fake = FakeKycProvider()
    monkeypatch.setattr(
        fake,
        "get_result",
        lambda _: fake.passed_result(str(uuid4().int)[:11], "Paul", "Clarke"),
    )
    monkeypatch.setattr(kyc_service, "get_kyc_provider", lambda: fake)

    for _ in range(2):
        kyc_service.verify_kyc(db, user)

    assert types(db, user) == ["verification_result"]
    assert subjects(outbox, user) == ["Your identity is verified"]


def test_the_last_failed_try(db, monkeypatch, outbox):
    user = create_user(db, verified=False)
    set_kyc(db, user, "in_progress")
    row = db.scalar(
        select(KycVerification).where(KycVerification.user_id == user.id)
    )
    fake = FakeKycProvider()
    monkeypatch.setattr(kyc_service, "get_kyc_provider", lambda: fake)

    for attempt in range(1, settings.kyc_max_attempts + 1):
        # The user can still try again, so there's nothing to announce.
        assert saved(db, user) == []
        row.status, row.reference = "in_progress", f"psv_{uuid4().hex[:24]}"
        db.commit()
        fake.results[row.reference] = fake.failed_result()
        kyc_service.verify_kyc(db, user)
        assert row.attempts == attempt

    told, = saved(db, user)
    assert told.title == "We couldn't verify your identity"
    assert len(subjects(outbox, user)) == 1


def test_an_identity_taken_a_moment_ago(db, monkeypatch, outbox):
    """Saving the approval fails. "You're verified" must go with it."""
    bvn = str(uuid4().int)[:11]
    winner, loser = create_user(db, verified=False), create_user(
        db, verified=False
    )
    set_kyc(db, winner, "approved")
    db.execute(
        update(KycVerification)
        .where(KycVerification.user_id == winner.id)
        .values(id_number_hash=kyc_service.hash_identity_number(bvn))
    )
    set_kyc(db, loser, "in_progress")
    fake = FakeKycProvider()
    monkeypatch.setattr(
        fake,
        "get_result",
        lambda _: fake.passed_result(bvn, "Paul", "Clarke"),
    )
    monkeypatch.setattr(kyc_service, "get_kyc_provider", lambda: fake)
    monkeypatch.setattr(
        kyc_service, "identity_approved_elsewhere", lambda *_: False
    )

    result = kyc_service.verify_kyc(db, loser)
    assert result["failure_reason"] == "identity_in_use"
    assert saved(db, loser) == []
    assert subjects(outbox, loser) == []


def test_texts_fit_their_columns():
    assert notifications.shorten("a" * 300, 300) == "a" * 300
    assert notifications.shorten("a" * 301, 300) == "a" * 299 + "…"
