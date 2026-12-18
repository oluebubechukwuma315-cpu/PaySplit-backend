import hashlib
import hmac
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

import app.services.kyc as kyc_service
from app.core.config import settings
from app.core.errors import AppError
from app.integrations.kyc.base import KycProviderError
from app.integrations.kyc.fake import FakeKycProvider
from app.models.audit_event import AuditEvent
from app.models.kyc_verification import KycVerification
from app.models.user import User
from app.services.kyc import start_kyc_session

# --------------------------------------------------
# TEST HELPERS
# --------------------------------------------------

def create_user(db, first_name="Ada", last_name="Obi"):
    user = User(
        first_name=first_name,
        last_name=last_name,
        email=f"kyc_notify_{uuid4().hex[:12]}@example.com",
        password_hash="test_password_hash",
        role="user",
        is_active=True,
        email_verified_at=datetime.now(UTC),

    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


def create_verification(db, user):
    verification = KycVerification(
        user_id=user.id,
        status="in_progress",
        reference=f"psv_{uuid4().hex[:24]}",
        attempts=0,
    )

    db.add(verification)
    db.commit()
    db.refresh(verification)

    return verification


def signed_headers(body):
    signature = hmac.new(
        settings.dojah_webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()

    return {
        "content-type": "application/json",
        "x-dojah-signature": signature,
    }


def send_webhook(client, reference):
    body = json.dumps({
        "reference_id": reference,
    }).encode()

    return client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers=signed_headers(body),
    )


def get_actions(db, user_id):
    events = db.scalars(
        select(AuditEvent).where(
            AuditEvent.user_id == user_id
        )
    ).all()

    return [event.action for event in events]


def install_email_spy(monkeypatch):
    sent_emails = []

    def fake_send_email(to, subject, html_body, text_body):
        sent_emails.append({
            "to": to,
            "subject": subject,
            "html": html_body,
            "text": text_body,
        })

    monkeypatch.setattr(
        kyc_service,
        "safe_send_email",
        fake_send_email,
    )

    return sent_emails


def install_fake_provider(monkeypatch):
    fake = FakeKycProvider()

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    return fake


# --------------------------------------------------
# TEST 1: AUTOMATIC APPROVAL
# --------------------------------------------------

def test_automatic_approval_records_audit_and_sends_email(
    client, db, monkeypatch
):
    user = create_user(db)

    verification = create_verification(db, user)

    fake = install_fake_provider(monkeypatch)
    sent_emails = install_email_spy(monkeypatch)

    identity_number = str(uuid4().int % 10**11).zfill(11)

    fake.results[verification.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    response = send_webhook(
        client,
        verification.reference,
    )

    assert response.status_code == 200

    db.refresh(verification)

    assert verification.status == "approved"
    assert "kyc_approved" in get_actions(db, user.id)

    assert fake.calls == 1

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == user.email
    assert sent_emails[0]["subject"] == "Your identity is verified"


# --------------------------------------------------
# TEST 2: AUTOMATIC FINAL REJECTION
# --------------------------------------------------

def test_automatic_rejection_records_audit_and_sends_email(
    client, db, monkeypatch
):
    user = create_user(db)

    verification = create_verification(db, user)

    # Make the next failed attempt reach the maximum.
    verification.attempts = settings.kyc_max_attempts - 1
    db.commit()

    fake = install_fake_provider(monkeypatch)
    sent_emails = install_email_spy(monkeypatch)

    fake.results[verification.reference] = fake.failed_result(
        failed_step="selfie"
    )

    response = send_webhook(
        client,
        verification.reference,
    )

    assert response.status_code == 200

    db.refresh(verification)

    assert verification.status == "rejected"
    assert verification.failure_reason == "selfie_failed"

    assert "kyc_rejected" in get_actions(db, user.id)

    assert fake.calls == 1

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == user.email
    assert sent_emails[0]["subject"] == "We couldn't verify your identity"


# --------------------------------------------------
# TEST 3: DUPLICATE WEBHOOK
# --------------------------------------------------

def test_duplicate_webhook_does_not_send_duplicate_email_or_audit(
    client, db, monkeypatch
):
    user = create_user(db)

    verification = create_verification(db, user)

    fake = install_fake_provider(monkeypatch)
    sent_emails = install_email_spy(monkeypatch)

    identity_number = str(uuid4().int % 10**11).zfill(11)

    fake.results[verification.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    first_response = send_webhook(
        client,
        verification.reference,
    )

    second_response = send_webhook(
        client,
        verification.reference,
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200

    assert fake.calls == 1
    assert len(sent_emails) == 1

    actions = get_actions(db, user.id)

    assert actions.count("kyc_approved") == 1


# --------------------------------------------------
# TEST 4: PENDING MANUAL REVIEW
# --------------------------------------------------

def test_pending_review_records_audit_without_decision_email(
    client, db, monkeypatch
):
    user = create_user(db)

    verification = create_verification(db, user)

    fake = install_fake_provider(monkeypatch)
    sent_emails = install_email_spy(monkeypatch)

    fake.results[verification.reference] = fake.passed_result(
        id_number=str(uuid4().int % 10**11).zfill(11),
        first_name="Different",
        last_name="Person",
    )

    response = send_webhook(
        client,
        verification.reference,
    )

    assert response.status_code == 200

    db.refresh(verification)

    assert verification.status == "pending_review"

    assert "kyc_pending_review" in get_actions(db, user.id)

    assert sent_emails == []
    assert fake.calls == 1

def create_ng_user(db):
    user = create_user(db)

    user.country = "NG"
    user.phone_number = f"080{uuid4().int % 10**8:08d}"

    db.commit()
    db.refresh(user)

    return user

def test_failed_verification_increments_attempts(
    client, db, monkeypatch
):
    user = create_user(db)
    verification = create_verification(db, user)

    fake = install_fake_provider(monkeypatch)

    fake.results[verification.reference] = fake.failed_result(
        failed_step="selfie"
    )

    response = send_webhook(client, verification.reference)

    assert response.status_code == 200

    db.refresh(verification)

    assert verification.attempts == 1
    assert verification.status == "action_required"


def test_user_can_retry_before_maximum_attempts(
    db, monkeypatch
):
    user = create_ng_user(db)
    verification = create_verification(db, user)

    verification.attempts = 1
    verification.status = "action_required"
    db.commit()

    install_fake_provider(monkeypatch)

    result = start_kyc_session(db, user)

    assert result["status"] == "in_progress"
    assert result["attempts_left"] == settings.kyc_max_attempts - 1


def test_rejected_user_cannot_start_another_session(
    db, monkeypatch
):
    user = create_ng_user(db)
    verification = create_verification(db, user)

    verification.attempts = settings.kyc_max_attempts
    verification.status = "rejected"
    db.commit()

    fake = install_fake_provider(monkeypatch)

    with pytest.raises(AppError):
        start_kyc_session(db, user)

    assert fake.calls == 0

def test_same_identity_cannot_be_approved_for_two_accounts(
    client, db, monkeypatch
):
    # First account
    user_a = create_user(db)
    verification_a = create_verification(db, user_a)

    # Second account
    user_b = create_user(db)
    verification_b = create_verification(db, user_b)

    fake = install_fake_provider(monkeypatch)
    sent_emails = install_email_spy(monkeypatch)

    identity_number = str(uuid4().int % 10**11).zfill(11)

    # First account passes verification
    fake.results[verification_a.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    response_a = send_webhook(client, verification_a.reference)
    assert response_a.status_code == 200

    db.refresh(verification_a)
    assert verification_a.status == "approved"

    # Second account submits the same identity
    fake.results[verification_b.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    response_b = send_webhook(client, verification_b.reference)
    assert response_b.status_code == 200

    db.refresh(verification_a)
    db.refresh(verification_b)

    # First account remains approved
    assert verification_a.status == "approved"

    # Second account must not be approved
    assert verification_b.status == "action_required"
    assert verification_b.failure_reason == "identity_in_use"

    # Identity collision must be recorded as an attempt
    assert verification_b.attempts == 1

    # Only the first account receives approval email
    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == user_a.email

def test_repeated_duplicate_identity_attempts_cause_rejection(
    client, db, monkeypatch
):
    user_a = create_user(db)
    verification_a = create_verification(db, user_a)

    user_b = create_user(db)
    verification_b = create_verification(db, user_b)

    fake = install_fake_provider(monkeypatch)
    sent_emails = install_email_spy(monkeypatch)

    identity_number = str(uuid4().int % 10**11).zfill(11)

    # Approve the first account.
    fake.results[verification_a.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    assert send_webhook(
        client, verification_a.reference
    ).status_code == 200

    # Set the second account one attempt below the limit.
    verification_b.attempts = settings.kyc_max_attempts - 1
    db.commit()

    # Submit the same identity.
    fake.results[verification_b.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    response = send_webhook(client, verification_b.reference)

    assert response.status_code == 200

    db.refresh(verification_a)
    db.refresh(verification_b)

    assert verification_a.status == "approved"
    assert verification_b.status == "rejected"
    assert verification_b.attempts == settings.kyc_max_attempts
    assert verification_b.failure_reason == "identity_in_use"

    assert "kyc_rejected" in get_actions(db, user_b.id)

    # One approval email and one final rejection email.
    assert len(sent_emails) == 2

def test_provider_failure_does_not_consume_kyc_attempt(
    db, monkeypatch
):
    user = create_ng_user(db)
    verification = create_verification(db, user)

    class BrokenProvider:
        def start_verification(self, **kwargs):
            raise KycProviderError("Provider unavailable")

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: BrokenProvider(),
    )

    with pytest.raises(AppError) as error:
        start_kyc_session(db, user)

    assert error.value.status == 503
    assert error.value.code == "kyc_provider_unavailable"

    db.refresh(verification)

    assert verification.attempts == 0
    assert verification.status == "in_progress"


def test_provider_recovers_and_session_can_start(
    db, monkeypatch
):
    user = create_ng_user(db)
    verification = create_verification(db, user)

    verification.status = "action_required"
    verification.attempts = 1
    db.commit()

    fake = install_fake_provider(monkeypatch)

    result = start_kyc_session(db, user)

    db.refresh(verification)

    assert result["status"] == "in_progress"
    assert verification.status == "in_progress"
    assert verification.attempts == 1
    assert fake.calls == 1
    assert verification.reference is not None
