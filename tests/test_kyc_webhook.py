
import hashlib
import hmac
import json
from datetime import UTC, datetime
from uuid import uuid4

import app.services.kyc as kyc_service
from app.core.config import settings
from app.integrations.kyc.fake import FakeKycProvider
from app.models.kyc_verification import KycVerification
from app.models.user import User


def create_test_user(db, first_name="Test", last_name="User"):
    user = User(
        first_name=first_name,
        last_name=last_name,
        email=f"webhook_{uuid4().hex[:12]}@example.com",
        password_hash="not_used_in_this_test",
        role="user",
        is_active=True,
        email_verified_at=datetime.now(UTC),
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


def create_active_verification(db, user):
    reference = f"psv_{uuid4().hex[:24]}"

    verification = KycVerification(
        user_id=user.id,
        status="in_progress",
        reference=reference,
        attempts=0,
    )

    db.add(verification)
    db.commit()
    db.refresh(verification)

    return verification


def signed_headers(body: bytes):
    signature = hmac.new(
        settings.dojah_webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()

    return {
        "content-type": "application/json",
        "x-dojah-signature": signature,
    }


def test_webhook_rejects_missing_signature(client, monkeypatch):
    fake = FakeKycProvider()

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    body = json.dumps(
        {"reference_id": "psv_unknown"}
    ).encode()

    response = client.post(
        "/api/v1/webhooks/dojah",
        content=body,
    )

    assert response.status_code == 401
    assert fake.calls == 0


def test_webhook_rejects_invalid_signature(client, monkeypatch):
    fake = FakeKycProvider()

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    body = json.dumps(
        {"reference_id": "psv_unknown"}
    ).encode()

    response = client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers={
            "content-type": "application/json",
            "x-dojah-signature": "invalid-signature",
        },
    )

    assert response.status_code == 401
    assert fake.calls == 0


def test_webhook_unknown_reference_is_acknowledged(
    client,
    monkeypatch,
):
    fake = FakeKycProvider()

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    body = json.dumps(
        {"reference_id": "psv_does_not_exist"}
    ).encode()

    response = client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers=signed_headers(body),
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert fake.calls == 0


def test_webhook_fetches_result_from_provider(
    client,
    db,
    monkeypatch,
):
    user = create_test_user(db)
    verification = create_active_verification(db, user)

    fake = FakeKycProvider()
    fake.results[verification.reference] = fake.failed_result(
        failed_step="selfie"
    )

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    body = json.dumps(
        {"reference_id": verification.reference}
    ).encode()

    response = client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers=signed_headers(body),
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert fake.calls == 1

    db.refresh(verification)

    assert verification.status == "action_required"
    assert verification.failure_reason == "selfie_failed"
    assert verification.attempts == 1


def test_webhook_body_cannot_override_provider_result(
    client,
    db,
    monkeypatch,
):
    user = create_test_user(db)
    verification = create_active_verification(db, user)

    fake = FakeKycProvider()
    fake.results[verification.reference] = fake.failed_result(
        failed_step="selfie"
    )

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    body = json.dumps(
        {
            "reference_id": verification.reference,
            "verification_status": "Completed",
            "status": True,
            "passed": True,
        }
    ).encode()

    response = client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers=signed_headers(body),
    )

    assert response.status_code == 200
    assert fake.calls == 1

    db.refresh(verification)

    assert verification.status == "action_required"
    assert verification.failure_reason == "selfie_failed"


def test_webhook_approves_using_provider_result(
    client,
    db,
    monkeypatch,
):
    user = create_test_user(
        db,
        first_name="Ada",
        last_name="Obi",
    )
    verification = create_active_verification(db, user)

    fake = FakeKycProvider()

    identity_number = str(uuid4().int % 10**11).zfill(11)

    fake.results[verification.reference] = fake.passed_result(
        id_number=identity_number,
        first_name="Ada",
        last_name="Obi",
    )

    monkeypatch.setattr(
        kyc_service,
        "get_kyc_provider",
        lambda: fake,
    )

    body = json.dumps(
        {"reference_id": verification.reference}
    ).encode()

    response = client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers=signed_headers(body),
    )

    assert response.status_code == 200
    assert fake.calls == 1

    db.refresh(verification)

    assert verification.status == "approved"
    assert verification.id_number_hash is not None
    assert verification.id_last4 == identity_number[-4:]
    assert identity_number not in str(verification.id_number_hash)
