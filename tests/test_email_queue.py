"""Emails wait in the database, and the mailer sends them."""

import os
import signal
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import mailer as mailer_module
from app import main, worker
from app.core.config import settings
from app.integrations.email import resend_sender
from app.integrations.email.base import EmailMessage
from app.mailer import mailer
from app.models.queued_email import QueuedEmail
from app.services import email_queue
from app.services.email_queue import (
    RESERVED_FOR,
    RETRY_AFTER,
    queue_code,
    queue_email,
    send_waiting_emails,
)
from tests.conftest import TestingSessionLocal
from tests.helpers import at_the_same_moment, create_user

REGISTER = "/api/v1/auth/register"


def message(subject="Hello", to="ada@example.com", text="Secret text"):
    return EmailMessage(to, subject, f"<p>{text}</p>", text)


def queue(db, *messages, code=False):
    for item in messages:
        (queue_code if code else queue_email)(db, item)
        db.commit()


def waiting(db):
    db.expire_all()
    return db.scalars(
        select(QueuedEmail).order_by(QueuedEmail.created_at)
    ).all()


def run():
    send_waiting_emails(TestingSessionLocal)


def make_due(db):
    db.execute(
        update(QueuedEmail)
        .where(QueuedEmail.next_attempt_at.is_not(None))
        .values(next_attempt_at=datetime.now(UTC))
    )
    db.commit()


@pytest.fixture
def sent(outbox):
    """What went out. Unlike outbox, looking at it sends nothing."""
    return outbox.sent


@pytest.fixture
def broken(monkeypatch):
    """An email server that's down. Remembers each try."""
    tries = []

    def fail(**email):
        tries.append(email)
        raise OSError(f"can't reach the server for {email['to']}")

    monkeypatch.setattr(email_queue, "send_email", fail)
    return tries


# --------------------------------------------------
# QUEUE
# --------------------------------------------------

def test_a_sent_email_leaves_nothing_behind(db, sent):
    queue(db, message())
    [row] = waiting(db)
    row_id = str(row.id)

    run()
    run()

    assert sent == [
        {
            "to": "ada@example.com",
            "subject": "Hello",
            "html": "<p>Secret text</p>",
            "text": "Secret text",
            "key": row_id,
        }
    ]
    assert waiting(db) == []


def test_undone_means_not_sent(db, sent):
    queue_email(db, message())
    db.flush()
    run()
    db.rollback()
    run()

    assert sent == []


def register(client, email):
    return client.post(
        REGISTER,
        json={
            "first_name": "Ada",
            "last_name": "Obi",
            "email": email,
            "password": "ValidPass123",
            "confirm_password": "ValidPass123",
        },
    )


def test_a_request_never_talks_to_the_email_server(client, db, broken):
    email = f"{uuid4().hex}@example.com"

    assert register(client, email).status_code == 201

    assert broken == []
    [row] = waiting(db)
    assert row.to_address == email
    assert row.expires_at is not None


def test_a_paused_sign_in_sends_one_email(client, db, sent):
    """The request ends with an error, but the email is still saved."""
    user = create_user(db)
    for _ in range(settings.login_max_failures + 1):
        response = client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "Wrong1234"},
        )
        assert response.status_code == 401

    run()

    assert [(mail["to"], mail["subject"]) for mail in sent] == [
        (user.email, "PaySplit sign-in paused")
    ]


def test_only_the_queue_sends():
    users = [
        path.name
        for path in Path("app").rglob("*.py")
        if "import send_email" in path.read_text()
    ]
    assert users == ["email_queue.py"]


# --------------------------------------------------
# CODES
# --------------------------------------------------

def test_a_new_code_replaces_the_old_email(client, db, sent):
    email = f"{uuid4().hex}@example.com"
    register(client, email)
    for path in ("verifyemail/resend", "verifyemail/resend"):
        client.post(f"/api/v1/auth/{path}", json={"email": email})
    for _ in range(2):
        client.post("/api/v1/auth/password/forgot", json={"email": email})
    assert all(row.expires_at for row in waiting(db))

    run()

    # One of each kind, and the code in it works.
    assert sorted(mail["subject"] for mail in sent) == [
        "Reset your PaySplit password",
        "Your PaySplit verification code",
    ]
    text = next(m["text"] for m in sent if "verification" in m["subject"])
    code = text.rstrip(".").split()[-1]
    response = client.post(
        "/api/v1/auth/verifyemail", json={"email": email, "code": code}
    )
    assert response.status_code == 200


def test_a_new_code_replaces_nothing_else(db):
    queue(db, message("Code", "ada@example.com"), code=True)
    queue(db, message("Code", "obi@example.com"), code=True)
    queue(db, message("Code", "ada@example.com"))
    queue(db, message("Code", "ada@example.com", "new"), code=True)

    assert [(row.to_address, row.text) for row in waiting(db)] == [
        ("obi@example.com", "Secret text"),
        ("ada@example.com", "Secret text"),
        ("ada@example.com", "new"),
    ]


def test_codes_go_first(db, sent):
    queue(db, message("Summary 1"), message("Summary 2"))
    queue(db, message("Code"), code=True)

    run()

    assert [m["subject"] for m in sent] == ["Code", "Summary 1", "Summary 2"]


def test_an_expired_code_is_never_sent(db, sent, caplog):
    queue(db, message("Code"), code=True)
    [row] = waiting(db)
    lifetime = row.expires_at - datetime.now(UTC)
    assert timedelta(minutes=settings.otp_ttl_minutes - 1) < lifetime
    assert lifetime <= timedelta(minutes=settings.otp_ttl_minutes)

    db.execute(update(QueuedEmail).values(expires_at=datetime.now(UTC)))
    db.commit()
    run()

    assert sent == []
    assert waiting(db) == []
    assert "Codes not sent in time: 1" in caplog.text


# --------------------------------------------------
# WHEN IT FAILS
# --------------------------------------------------

def test_it_tries_again_later(db, broken, caplog):
    queue(db, message())

    for number, pause in enumerate(RETRY_AFTER, start=1):
        before = datetime.now(UTC)
        run()
        run()  # Not due yet.
        [row] = waiting(db)
        assert row.attempts == len(broken) == number
        assert before + pause <= row.next_attempt_at
        assert row.next_attempt_at <= datetime.now(UTC) + pause
        assert row.text == "Secret text"
        make_due(db)

    run()
    [row] = waiting(db)
    assert row.attempts == len(RETRY_AFTER) + 1
    assert row.next_attempt_at is None
    assert (row.html, row.text) == ("", "")
    assert row.last_error.startswith("OSError: can't reach")

    make_due(db)
    run()
    assert len(broken) == len(RETRY_AFTER) + 1
    # Always the same email, as far as Resend knows.
    assert {email["key"] for email in broken} == {str(row.id)}

    assert "Email given up" in caplog.text
    assert "ada@example.com" not in caplog.text
    assert "Secret" not in caplog.text


def test_tries_end_before_resend_forgets_the_key():
    assert sum(RETRY_AFTER, timedelta()) < timedelta(hours=24)


def test_a_bad_address_doesnt_stop_the_others(db, sent, monkeypatch):
    def picky(**email):
        if email["to"].startswith("bad"):
            raise OSError("refused")
        sent.append(email)

    monkeypatch.setattr(email_queue, "send_email", picky)
    queue(db, message(to="bad@example.com"), message(to="good@example.com"))

    run()

    assert [mail["to"] for mail in sent] == ["good@example.com"]
    assert [row.to_address for row in waiting(db)] == ["bad@example.com"]


def test_a_server_that_is_down_isnt_asked_for_everyone(db, broken):
    queue(db, *[message(str(number)) for number in range(5)])

    run()

    assert [email["subject"] for email in broken] == ["0", "1", "2"]


def test_we_stop_in_the_middle_of_sending(db, sent, monkeypatch):
    """The server dies. Someone else sends it, a bit later."""

    class Killed(BaseException):
        pass

    def die(**email):
        sent.append(email)
        raise Killed

    queue(db, message())
    with monkeypatch.context() as patch:
        patch.setattr(email_queue, "send_email", die)
        with pytest.raises(Killed):
            run()

    run()
    assert len(sent) == 1

    db.execute(
        update(QueuedEmail).values(
            next_attempt_at=QueuedEmail.next_attempt_at - RESERVED_FOR
        )
    )
    db.commit()
    run()

    # Twice is better than never, and Resend sees it's the same one.
    assert len(sent) == 2
    assert sent[0]["key"] == sent[1]["key"]
    assert waiting(db) == []


# --------------------------------------------------
# SEVERAL AT ONCE
# --------------------------------------------------

def test_two_mailers_never_send_the_same_email(db, sent, monkeypatch):
    def slow(**email):
        time.sleep(0.01)
        sent.append(email)

    monkeypatch.setattr(email_queue, "send_email", slow)
    queue(db, *[message(str(number)) for number in range(12)])

    at_the_same_moment(*[lambda _: run()] * 4)

    assert sorted(int(mail["subject"]) for mail in sent) == list(range(12))
    assert waiting(db) == []


def test_a_new_code_while_the_old_one_is_going_out(db, monkeypatch, caplog):
    """Sending holds no lock, so asking for a new code never waits."""
    tries = []

    def ask_for_another(**email):
        tries.append(email["text"])
        if len(tries) == 1:
            with TestingSessionLocal() as other:
                queue(other, message("Code", text="new"), code=True)
            raise OSError("and then it fails")

    monkeypatch.setattr(email_queue, "send_email", ask_for_another)
    queue(db, message("Code", text="old"), code=True)

    run()

    assert tries == ["old", "new"]
    assert waiting(db) == []


# --------------------------------------------------
# WHO RUNS IT
# --------------------------------------------------

def wait_until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_the_mailer_works_by_itself(db, sent, monkeypatch, caplog):
    monkeypatch.setattr(mailer_module, "SECONDS_BETWEEN_RUNS", 0.02)
    monkeypatch.setattr(mailer_module, "SECONDS_AFTER_ERROR", 0.02)
    problems = [RuntimeError("database is away")]

    def unlucky(new_session):
        if problems:
            raise problems.pop()
        send_waiting_emails(new_session)

    monkeypatch.setattr(mailer_module, "send_waiting_emails", unlucky)
    threads = threading.active_count()

    with mailer(TestingSessionLocal):
        queue(db, message("One"))
        wait_until(lambda: len(sent) == 1)
        queue(db, message("Two"))
        wait_until(lambda: len(sent) == 2)

    assert "Mailer failed." in caplog.text
    assert threading.active_count() == threads
    queue(db, message("Three"))
    time.sleep(0.1)
    assert len(sent) == 2


def test_the_worker_sends_while_its_jobs_are_busy(db, sent, monkeypatch):
    """The job only ends once the email is out."""

    def busy(_):
        queue(db, message("From a busy worker"))
        try:
            wait_until(lambda: len(sent) == 1)
        finally:
            # Otherwise the worker, and this test, would never end.
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(worker, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(worker, "JOBS", [busy])
    monkeypatch.setattr(worker.sys, "argv", ["worker"])
    monkeypatch.setattr(mailer_module, "SECONDS_BETWEEN_RUNS", 0.02)
    before = {
        name: signal.getsignal(name)
        for name in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        worker.main()
    finally:
        for name, handler in before.items():
            signal.signal(name, handler)

    assert [mail["subject"] for mail in sent] == ["From a busy worker"]


def test_the_worker_with_once_sends_too(db, sent, monkeypatch):
    monkeypatch.setattr(worker, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(
        worker,
        "JOBS",
        [lambda new_session: queue(db, message("From a job"))],
    )
    monkeypatch.setattr(worker.sys, "argv", ["worker", "--once"])

    worker.main()

    assert [mail["subject"] for mail in sent] == ["From a job"]


@pytest.mark.parametrize("setting", [True, False])
def test_the_api_only_sends_when_told_to(db, sent, monkeypatch, setting):
    monkeypatch.setattr(settings, "send_emails_in_api", setting)
    monkeypatch.setattr(main, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(mailer_module, "SECONDS_BETWEEN_RUNS", 0.02)
    queue(db, message())

    with TestClient(main.app):
        if setting:
            wait_until(lambda: len(sent) == 1)
        else:
            time.sleep(0.2)

    assert len(sent) == int(setting)


# --------------------------------------------------
# RESEND
# --------------------------------------------------

@pytest.mark.parametrize("key", ["abc", ""])
def test_resend_gets_the_key(monkeypatch, key):
    calls = []

    class Fine:
        def raise_for_status(self):
            pass

    def post(url, **request):
        calls.append(request)
        return Fine()

    monkeypatch.setattr(resend_sender.httpx, "post", post)
    sender = resend_sender.ResendEmailSender("re_test", "PaySplit <a@b.c>")
    sender.send(EmailMessage("a@b.c", "S", "<p>h</p>", "t", key))

    headers = calls[0]["headers"]
    assert headers["Authorization"] == "Bearer re_test"
    assert headers.get("Idempotency-Key") == (key or None)
