"""KYC flow tests: profile, sessions, result paths, parser and the gate."""

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import APIRouter

import app.services.kyc as kyc_service
from app.api.deps import VerifiedUser
from app.core.config import settings
from app.core.errors import AppError
from app.core.security import hash_password
from app.integrations.kyc.base import VerificationResult
from app.integrations.kyc.dojah import parse_result
from app.integrations.kyc.fake import FakeKycProvider
from app.main import app
from app.models.kyc_verification import KycVerification
from app.models.user import User
from app.schemas.profile import ProfileUpdateRequest
from app.services.profile import update_profile

PASSWORD = "KycFlow123"

# Stand-in for a future money endpoint, to test the gate.
gate_router = APIRouter()


@gate_router.get("/api/v1/_test/money")
def money_endpoint(current: VerifiedUser):
    return {"ok": True}


app.include_router(gate_router)


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def random_bvn():
    return str(secrets.randbelow(10**11)).zfill(11)


def create_user(db, first_name="Ada", last_name="Obi", with_profile=True):
    user = User(
        first_name=first_name,
        last_name=last_name,
        email=f"kyc_flow_{uuid4().hex[:12]}@example.com",
        password_hash=hash_password(PASSWORD),
        role="user",
        is_active=True,
        email_verified_at=datetime.now(UTC),
        country="NG" if with_profile else None,
        phone_number="+2348031234567" if with_profile else None,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


def login(client, user):
    response = client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
    )

    assert response.status_code == 200

    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def fake(monkeypatch):
    provider = FakeKycProvider()
    monkeypatch.setattr(kyc_service, "get_kyc_provider", lambda: provider)
    return provider


@pytest.fixture
def emails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        kyc_service,
        "safe_send_email",
        lambda to, subject, html, text="": sent.append(subject),
    )
    return sent


def get_row(db, user):
    db.expire_all()
    return db.query(KycVerification).filter_by(user_id=user.id).one()


def send_webhook(client, reference):
    body = json.dumps({"reference_id": reference}).encode()
    signature = hmac.new(
        settings.dojah_webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()

    return client.post(
        "/api/v1/webhooks/dojah",
        content=body,
        headers={
            "content-type": "application/json",
            "x-dojah-signature": signature,
        },
    )


def sandbox_entity(
    verification_status="Completed",
    status=True,
    selfie_ok=True,
    typed_bvn="22222222222",
    record_bvn="22200000081",
):
    """Shaped like Dojah's real sandbox answer (trimmed)."""
    return {
        "verification_status": verification_status,
        "status": status,
        "reference_id": "psv_test",
        "id_type": "BVN",
        "value": typed_bvn,
        "data": {
            "government_data": {
                "status": True,
                "data": {
                    "bvn": {
                        "entity": {
                            "bvn": record_bvn,
                            "first_name": "IFEANYI",
                            "last_name": "OKERE",
                        }
                    }
                },
            },
            "selfie": {
                "status": selfie_ok,
                "message": (
                    "Successful" if selfie_ok
                    else "Liveness Validaton Failed"
                ),
            },
        },
    }


# --------------------------------------------------
# PARSER
# --------------------------------------------------

def test_parser_reads_the_government_record_not_the_typed_value():
    result = parse_result(sandbox_entity())

    assert result.passed is True
    assert result.id_number == "22200000081"
    assert result.first_name == "IFEANYI"
    assert result.last_name == "OKERE"


def test_parser_reports_the_failed_step():
    result = parse_result(
        sandbox_entity("Failed", status=False, selfie_ok=False)
    )

    assert result.passed is False
    assert result.failed_step == "selfie"
    assert result.provider_status == "Failed"


def test_dojah_failed_status_asks_to_retry(client, db, fake):
    user = create_user(db)
    headers = login(client, user)

    client.post("/api/v1/kyc/session", headers=headers)
    fake.results[list(fake.sessions)[-1]] = parse_result(
        sandbox_entity("Failed", status=False, selfie_ok=False)
    )

    response = client.post("/api/v1/kyc/verify", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "action_required"
    assert body["failure_reason"] == "selfie_failed"
    assert body["attempts_left"] == 2


def test_completed_is_not_passed(client, db, fake):
    user = create_user(db, "Ifeanyi", "Okere")
    headers = login(client, user)

    client.post("/api/v1/kyc/session", headers=headers)
    fake.results[list(fake.sessions)[-1]] = parse_result(
        sandbox_entity("Completed", status=True, selfie_ok=False)
    )

    body = client.post("/api/v1/kyc/verify", headers=headers).json()

    assert body["status"] == "action_required"
    assert body["failure_reason"] == "selfie_failed"


# --------------------------------------------------
# PROFILE
# --------------------------------------------------

def test_profile_normalises_phone_and_rejects_other_countries(client, db):
    user = create_user(db, with_profile=False)
    headers = login(client, user)

    wrong_country = client.put(
        "/api/v1/profile",
        json={"country": "GH", "phone_number": "0803 123 4567"},
        headers=headers,
    )
    bad_phone = client.put(
        "/api/v1/profile",
        json={"country": "NG", "phone_number": "12345"},
        headers=headers,
    )
    good = client.put(
        "/api/v1/profile",
        json={"country": "ng", "phone_number": "0803 123 4567"},
        headers=headers,
    )

    assert wrong_country.status_code == 422
    assert bad_phone.status_code == 422
    assert good.status_code == 200
    assert good.json() == {
        "first_name": "Ada",
        "last_name": "Obi",
        "country": "NG",
        "phone_number": "+2348031234567",
    }


def test_country_locked_once_kyc_started(db):
    # Only NG passes the schema, so call the service directly.
    user = create_user(db)
    db.add(KycVerification(user_id=user.id, status="in_progress"))
    db.commit()

    data = ProfileUpdateRequest.model_construct(
        country="GH",
        phone_number="+233201234567",
    )

    with pytest.raises(AppError) as error:
        update_profile(db, user, data)

    assert error.value.status == 409
    assert error.value.code == "profile_locked"


# --------------------------------------------------
# STATUS AND SESSION
# --------------------------------------------------

def test_new_user_is_not_started_with_no_limits(client, db):
    user = create_user(db, with_profile=False)
    headers = login(client, user)

    before = client.get("/api/v1/kyc", headers=headers).json()

    client.put(
        "/api/v1/profile",
        json={"country": "NG", "phone_number": "08031234567"},
        headers=headers,
    )
    after = client.get("/api/v1/kyc", headers=headers).json()

    assert before["status"] == "not_started"
    assert before["tier"] == 0
    assert before["limits"] == {
        "single_transfer_limit": 0,
        "daily_outgoing_limit": 0,
    }
    assert before["next_step"] == "complete_profile"
    assert after["next_step"] == "start_verification"


def test_session_requires_profile(client, db, fake):
    user = create_user(db, with_profile=False)
    headers = login(client, user)

    response = client.post("/api/v1/kyc/session", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "profile_incomplete"
    assert fake.calls == 0


def test_session_returns_link_and_stores_reference(client, db, fake):
    user = create_user(db)
    headers = login(client, user)

    response = client.post("/api/v1/kyc/session", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "in_progress"
    assert body["verification_url"].startswith("https://")

    reference = list(fake.sessions)[-1]
    assert fake.sessions[reference]["first_name"] == "Ada"
    assert fake.sessions[reference]["last_name"] == "Obi"
    assert fake.sessions[reference]["user_ref"] == str(user.id)
    assert get_row(db, user).reference == reference


def test_new_session_replaces_the_old_one(client, db, fake):
    user = create_user(db)
    headers = login(client, user)

    client.post("/api/v1/kyc/session", headers=headers)
    first_reference = list(fake.sessions)[-1]
    client.post("/api/v1/kyc/session", headers=headers)

    fake.results[first_reference] = FakeKycProvider.passed_result(
        random_bvn(), "Ada", "Obi",
    )

    verify = client.post("/api/v1/kyc/verify", headers=headers)
    webhook = send_webhook(client, first_reference)

    assert verify.json()["status"] == "in_progress"
    assert webhook.status_code == 200
    assert get_row(db, user).status == "in_progress"


# --------------------------------------------------
# RESULT PATHS
# --------------------------------------------------

def test_verify_before_user_finishes_changes_nothing(client, db, fake):
    user = create_user(db)
    headers = login(client, user)
    client.post("/api/v1/kyc/session", headers=headers)
    reference = list(fake.sessions)[-1]

    no_result = client.post("/api/v1/kyc/verify", headers=headers).json()

    fake.results[reference] = VerificationResult(
        provider_status="Ongoing",
        passed=False,
    )
    ongoing = client.post("/api/v1/kyc/verify", headers=headers).json()

    for body in (no_result, ongoing):
        assert body["status"] == "in_progress"
        assert body["attempts_left"] == 3


def test_abandoned_session_is_not_counted(client, db, fake):
    user = create_user(db)
    headers = login(client, user)
    client.post("/api/v1/kyc/session", headers=headers)

    fake.results[list(fake.sessions)[-1]] = VerificationResult(
        provider_status="Abandoned",
        passed=False,
    )

    body = client.post("/api/v1/kyc/verify", headers=headers).json()

    assert body["status"] == "action_required"
    assert body["failure_reason"] == "verification_abandoned"
    assert body["attempts_left"] == 3


def test_passed_without_government_record_is_not_counted(client, db, fake):
    user = create_user(db)
    headers = login(client, user)
    client.post("/api/v1/kyc/session", headers=headers)

    fake.results[list(fake.sessions)[-1]] = VerificationResult(
        provider_status="Completed",
        passed=True,
    )

    body = client.post("/api/v1/kyc/verify", headers=headers).json()

    assert body["status"] == "action_required"
    assert body["failure_reason"] == "identity_data_missing"
    assert body["attempts_left"] == 3


def test_provider_outage_on_verify_changes_nothing(client, db, fake):
    user = create_user(db)
    headers = login(client, user)
    client.post("/api/v1/kyc/session", headers=headers)
    fake.down = True

    response = client.post("/api/v1/kyc/verify", headers=headers)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "kyc_provider_unavailable"
    row = get_row(db, user)
    assert row.status == "in_progress"
    assert row.attempts == 0


def test_approval_email_sent_only_after_commit(db, fake, emails, monkeypatch):
    """Another account is approved with the same BVN between our
    duplicate check and our commit. The user must not be told they
    are verified."""
    bvn = random_bvn()
    winner = create_user(db)
    db.add(
        KycVerification(
            user_id=winner.id,
            status="approved",
            id_number_hash=kyc_service.hash_identity_number(bvn),
        )
    )
    db.commit()

    loser = create_user(db)
    row = KycVerification(
        user_id=loser.id,
        status="in_progress",
        reference=f"psv_{uuid4().hex[:24]}",
    )
    db.add(row)
    db.commit()
    fake.results[row.reference] = FakeKycProvider.passed_result(
        bvn, "Ada", "Obi",
    )

    # Make the duplicate check miss, as it would in the race.
    monkeypatch.setattr(
        kyc_service,
        "identity_approved_elsewhere",
        lambda *args: False,
    )

    result = kyc_service.verify_kyc(db, loser)

    assert result["status"] == "action_required"
    assert result["failure_reason"] == "identity_in_use"
    assert "Your identity is verified" not in emails


# --------------------------------------------------
# GATE AND ADMIN
# --------------------------------------------------

def test_money_endpoint_requires_approved_kyc(client, db, fake):
    user = create_user(db)
    headers = login(client, user)

    before = client.get("/api/v1/_test/money", headers=headers)

    client.post("/api/v1/kyc/session", headers=headers)
    fake.results[list(fake.sessions)[-1]] = FakeKycProvider.passed_result(
        random_bvn(), "Ada", "Obi",
    )
    client.post("/api/v1/kyc/verify", headers=headers)

    after = client.get("/api/v1/_test/money", headers=headers)

    assert before.status_code == 403
    assert before.json()["error"]["code"] == "kyc_required"
    assert after.status_code == 200


def test_admin_review_rejects_bad_user_id(client, db):
    admin = create_user(db)
    admin.role = "admin"
    db.commit()

    response = client.post(
        "/api/v1/admin/kyc/not-a-uuid/review",
        json={"decision": "approve"},
        headers=login(client, admin),
    )

    assert response.status_code == 422
