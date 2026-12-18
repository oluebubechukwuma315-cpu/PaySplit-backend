import re
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.models.audit_event import AuditEvent
from app.models.one_time_code import OneTimeCode
from app.models.user import User
from app.services import auth

BASE = "/api/v1/auth"
PASSWORD = "ValidPass123"


def unique_email():
    return f"user_{uuid4().hex[:12]}@example.com"


def capture_emails(monkeypatch):
    sent = []

    monkeypatch.setattr(
        auth,
        "send_email",
        lambda **kwargs: sent.append(kwargs),
    )

    return sent


def extract_code(sent):
    pattern = rf"\b\d{{{settings.otp_length}}}\b"
    match = re.search(pattern, sent[-1]["text"])

    assert match is not None
    return match.group()


def register_user(client, monkeypatch, email=None):
    sent = capture_emails(monkeypatch)
    email = email or unique_email()

    response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "John",
            "last_name": "Doe",
            "email": email,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )

    assert response.status_code == 201

    return email, sent


def verified_user(client, monkeypatch):
    email, sent = register_user(client, monkeypatch)

    code = extract_code(sent)

    response = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": email,
            "code": code,
        },
    )

    assert response.status_code == 200

    return email, response.json()


# -------------------------
# Registration
# -------------------------


def test_register_success(client, monkeypatch):
    _email, sent = register_user(client, monkeypatch)
    response = client.post(
        f"{BASE}/password/forgot",
        json={"email": unique_email()},
    )

    assert response.status_code == 202
    assert response.json()["message"] == (
        "If the account exists, password reset instructions will be sent."
    )

    assert sent[0]["subject"] == "Your PaySplit verification code"


def test_register_rejects_invalid_email(client):
    response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "John",
            "last_name": "Doe",
            "email": "invalid-email",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )

    assert response.status_code == 422


def test_register_rejects_short_password(client):
    response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "John",
            "last_name": "Doe",
            "email": unique_email(),
            "password": "abc",
            "confirm_password": "abc",
        },
    )

    assert response.status_code == 422


def test_register_rejects_password_mismatch(client):
    response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "John",
            "last_name": "Doe",
            "email": unique_email(),
            "password": PASSWORD,
            "confirm_password": "Different123",
        },
    )

    assert response.status_code == 422


def test_register_rejects_missing_fields(client):
    response = client.post(
        f"{BASE}/register",
        json={"email": unique_email()},
    )

    assert response.status_code == 422


def test_register_existing_verified_email(client, monkeypatch):
    email, _ = verified_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "John",
            "last_name": "Doe",
            "email": email,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )

    assert response.status_code == 201
    assert "Check your email" in response.json()["message"]


# -------------------------
# Email verification
# -------------------------

def test_verify_email_success(client, monkeypatch):
    email, sent = register_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": email,
            "code": extract_code(sent),
        },
    )

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.json()["refresh_token"]


def test_verify_rejects_invalid_code_format(client):
    response = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": unique_email(),
            "code": "12",
        },
    )

    assert response.status_code == 422


def test_verify_rejects_wrong_code(client, monkeypatch):
    email, sent = register_user(client, monkeypatch)

    correct_code = extract_code(sent)
    wrong_code = (
        "0" * settings.otp_length
        if correct_code != "0" * settings.otp_length
        else "1" * settings.otp_length
    )

    response = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": email,
            "code": wrong_code,
        },
    )

    assert response.status_code == 400


def test_verify_rejects_reused_code(client, monkeypatch):
    email, sent = register_user(client, monkeypatch)
    code = extract_code(sent)

    first = client.post(
        f"{BASE}/verifyemail",
        json={"email": email, "code": code},
    )

    second = client.post(
        f"{BASE}/verifyemail",
        json={"email": email, "code": code},
    )

    assert first.status_code == 200
    assert second.status_code == 400


def test_resend_verification_code(client, monkeypatch):
    email, sent = register_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/verifyemail/resend",
        json={"email": email},
    )

    assert response.status_code == 202
    assert len(sent) == 2

    verify = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": email,
            "code": extract_code(sent),
        },
    )

    assert verify.status_code == 200


def test_resend_unknown_email(client):
    response = client.post(
        f"{BASE}/verifyemail/resend",
        json={"email": unique_email()},
    )

    assert response.status_code == 202


# -------------------------
# Login
# -------------------------

def test_login_success(client, monkeypatch):
    email, _ = verified_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": PASSWORD,
        },
    )

    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.json()["refresh_token"]


def test_login_rejects_wrong_password(client, monkeypatch):
    email, _ = verified_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": "WrongPassword123",
        },
    )

    assert response.status_code == 401


def test_login_rejects_unknown_email(client):
    response = client.post(
        f"{BASE}/login",
        json={
            "email": unique_email(),
            "password": PASSWORD,
        },
    )

    assert response.status_code == 401


def test_unknown_email_and_wrong_password_same_response(
    client, monkeypatch
):
    email, _ = verified_user(client, monkeypatch)

    wrong_password = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": "WrongPassword123",
        },
    )

    unknown_email = client.post(
        f"{BASE}/login",
        json={
            "email": unique_email(),
            "password": PASSWORD,
        },
    )

    assert wrong_password.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


def test_login_rejects_unverified_user(client, monkeypatch):
    email, _ = register_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": PASSWORD,
        },
    )

    assert response.status_code == 403


def test_login_locks_account_after_failed_attempts(
    client, monkeypatch
):
    email, _ = verified_user(client, monkeypatch)

    for _ in range(settings.login_max_failures):
        response = client.post(
            f"{BASE}/login",
            json={
                "email": email,
                "password": "WrongPassword123",
            },
        )

        assert response.status_code == 401

    response = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": PASSWORD,
        },
    )

    assert response.status_code == 401


# -------------------------
# Current user
# -------------------------

def test_me_requires_authentication(client):
    response = client.get(f"{BASE}/me")

    assert response.status_code == 401


def test_me_returns_authenticated_user(client, monkeypatch):
    email, tokens = verified_user(client, monkeypatch)

    response = client.get(
        f"{BASE}/me",
        headers={
            "Authorization": f"Bearer {tokens['access_token']}"
        },
    )

    assert response.status_code == 200
    assert response.json()["email"] == email


# -------------------------
# Refresh token
# -------------------------

def test_refresh_rotates_tokens(client, monkeypatch):
    _, tokens = verified_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/refresh",
        json={
            "refresh_token": tokens["refresh_token"],
        },
    )

    assert response.status_code == 200

    new_tokens = response.json()

    assert new_tokens["refresh_token"] != tokens["refresh_token"]

    old_token = client.post(
        f"{BASE}/refresh",
        json={
            "refresh_token": tokens["refresh_token"],
        },
    )

    assert old_token.status_code == 401


def test_refresh_rejects_empty_token(client):
    response = client.post(
        f"{BASE}/refresh",
        json={"refresh_token": ""},
    )

    assert response.status_code == 422


# -------------------------
# Logout
# -------------------------

def test_logout_revokes_session(client, monkeypatch):
    _, tokens = verified_user(client, monkeypatch)

    response = client.post(
        f"{BASE}/logout",
        json={
            "refresh_token": tokens["refresh_token"],
        },
    )

    assert response.status_code == 204

    me = client.get(
        f"{BASE}/me",
        headers={
            "Authorization": f"Bearer {tokens['access_token']}"
        },
    )

    assert me.status_code == 401


def test_logout_rejects_empty_token(client):
    response = client.post(
        f"{BASE}/logout",
        json={"refresh_token": ""},
    )

    assert response.status_code == 422


# -------------------------
# Forgot and reset password
# -------------------------

def test_forgot_password_unknown_email(client):
    response = client.post(
        f"{BASE}/password/forgot",
        json={"email": unique_email()},
    )

    assert response.status_code == 202


def test_reset_password_success(client, monkeypatch):
    email, tokens = verified_user(client, monkeypatch)
    sent = capture_emails(monkeypatch)

    forgot = client.post(
        f"{BASE}/password/forgot",
        json={"email": email},
    )

    assert forgot.status_code == 202

    reset = client.post(
        f"{BASE}/password/reset",
        json={
            "email": email,
            "code": extract_code(sent),
            "new_password": "NewPassword123",
        },
    )

    assert reset.status_code == 204

    old_session = client.get(
        f"{BASE}/me",
        headers={
            "Authorization": f"Bearer {tokens['access_token']}"
        },
    )

    assert old_session.status_code == 401

    login = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": "NewPassword123",
        },
    )

    assert login.status_code == 200


def test_reset_password_rejects_wrong_code(client, monkeypatch):
    email, _ = verified_user(client, monkeypatch)
    sent = capture_emails(monkeypatch)

    client.post(
        f"{BASE}/password/forgot",
        json={"email": email},
    )

    correct_code = extract_code(sent)
    wrong_code = (
        "0" * settings.otp_length
        if correct_code != "0" * settings.otp_length
        else "1" * settings.otp_length
    )

    response = client.post(
        f"{BASE}/password/reset",
        json={
            "email": email,
            "code": wrong_code,
            "new_password": "NewPassword123",
        },
    )

    assert response.status_code == 400


# -------------------------
# Change password
# -------------------------

def test_change_password_success(client, monkeypatch):
    email, first_tokens = verified_user(client, monkeypatch)

    second_login = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": PASSWORD,
        },
    )

    assert second_login.status_code == 200
    current_tokens = second_login.json()

    response = client.post(
        f"{BASE}/password/change",
        headers={
            "Authorization": (
                f"Bearer {current_tokens['access_token']}"
            )
        },
        json={
            "current_password": PASSWORD,
            "new_password": "ChangedPassword123",
        },
    )

    assert response.status_code == 204

    current_session = client.get(
        f"{BASE}/me",
        headers={
            "Authorization": (
                f"Bearer {current_tokens['access_token']}"
            )
        },
    )

    old_session = client.get(
        f"{BASE}/me",
        headers={
            "Authorization": (
                f"Bearer {first_tokens['access_token']}"
            )
        },
    )

    assert current_session.status_code == 200
    assert old_session.status_code == 401

    new_login = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": "ChangedPassword123",
        },
    )

    assert new_login.status_code == 200


def test_change_password_rejects_wrong_current_password(
    client, monkeypatch, db
):
    email, tokens = verified_user(client, monkeypatch)

    user = db.scalar(
        select(User).where(User.email == email)
    )
    original_password_hash = user.password_hash

    response = client.post(
        f"{BASE}/password/change",
        headers={
            "Authorization": f"Bearer {tokens['access_token']}"
        },
        json={
            "current_password": "WrongPassword123",
            "new_password": "ChangedPassword123",
        },
    )

    assert response.status_code == 400

    db.expire_all()
    user = db.scalar(
        select(User).where(User.email == email)
    )

    audit_event = db.scalar(
        select(AuditEvent).where(
            AuditEvent.user_id == user.id,
            AuditEvent.action == "password_change_failed",
        )
    )

    assert user.password_hash == original_password_hash
    assert audit_event is not None


def test_change_password_requires_authentication(client):
    response = client.post(
        f"{BASE}/password/change",
        json={
            "current_password": PASSWORD,
            "new_password": "ChangedPassword123",
        },
    )

    assert response.status_code == 401

def test_change_password_rate_limit(client, monkeypatch):
    _, tokens = verified_user(client, monkeypatch)

    headers = {
        "Authorization": f"Bearer {tokens['access_token']}"
    }
    payload = {
        "current_password": "WrongPassword123",
        "new_password": "ChangedPassword123",
    }

    for _ in range(5):
        response = client.post(
            f"{BASE}/password/change",
            headers=headers,
            json=payload,
        )
        assert response.status_code == 400

    response = client.post(
        f"{BASE}/password/change",
        headers=headers,
        json=payload,
    )

    assert response.status_code == 429

def test_reregister_unverified_does_not_replace_password(client):
    email = unique_email()

    first_response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "password": "OldPassword123",
            "confirm_password": "OldPassword123",
        },
    )
    assert first_response.status_code == 201

    second_response = client.post(
        f"{BASE}/register",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "password": "NewPassword123",
            "confirm_password": "NewPassword123",
        },
    )
    assert second_response.status_code == 201

    old_password_login = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": "OldPassword123",
        },
    )
    assert old_password_login.status_code == 403

    new_password_login = client.post(
        f"{BASE}/login",
        json={
            "email": email,
            "password": "NewPassword123",
        },
    )
    assert new_password_login.status_code == 401

def test_code_locked_after_max_attempts(client, monkeypatch, db):
    email, sent = register_user(client, monkeypatch)

    user = db.scalar(
        select(User).where(User.email == email)
    )

    code = extract_code(sent)

    wrong_code = "000000" if code != "000000" else "111111"

    for _ in range(settings.otp_max_attempts):
        response = client.post(
            f"{BASE}/verifyemail",
            json={
                "email": email,
                "code": wrong_code,
            },
        )
        assert response.status_code != 200

    response = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": email,
            "code": code,
        },
    )

    assert response.status_code != 200

    db.expire_all()

    stored_code = db.scalar(
        select(OneTimeCode).where(
            OneTimeCode.user_id == user.id,
            OneTimeCode.purpose == "verify_email",
        )
    )

    assert stored_code.attempts == settings.otp_max_attempts
    assert stored_code.consumed_at is not None

def test_expired_code_rejected(client, monkeypatch, db):
    email, sent = register_user(client, monkeypatch)

    user = db.scalar(
        select(User).where(User.email == email)
    )

    stored_code = db.scalar(
        select(OneTimeCode).where(
            OneTimeCode.user_id == user.id,
            OneTimeCode.purpose == "verify_email",
        )
    )

    stored_code.expires_at = auth.utc_now() - timedelta(minutes=1)
    db.commit()

    code = extract_code(sent)

    response = client.post(
        f"{BASE}/verifyemail",
        json={
            "email": email,
            "code": code,
        },
    )

    assert response.status_code != 200

    db.expire_all()
    db.refresh(stored_code)

    assert stored_code.consumed_at is not None
