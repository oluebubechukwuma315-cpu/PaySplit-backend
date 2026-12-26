
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    generate_otp,
    hash_otp,
    hash_password,
    hash_token,
    verify_password,
)
from app.integrations.email.base import EmailMessage
from app.models.audit_event import AuditEvent
from app.models.auth_session import AuthSession
from app.models.one_time_code import OneTimeCode
from app.models.user import User
from app.schemas.auth import UserOut
from app.services.email_queue import queue_code, queue_email
from app.services.messages import password_changed

logger = logging.getLogger(__name__)


def utc_now():
    return datetime.now(UTC)


def record_audit(
    db: Session,
    action: str,
    user_id=None,
    ip=None,
    user_agent=None,
    details=None,
):
    """Add an audit event to the current database transaction."""
    db.add(
        AuditEvent(
            user_id=user_id,
            action=action,
            ip=ip,
            user_agent=user_agent,
            details=details,
        )
    )


def issue_code(db: Session, user: User, purpose: str) -> str:
    """Invalidate previous codes and create a new one."""
    now = utc_now()

    previous_codes = db.scalars(
        select(OneTimeCode).where(
            OneTimeCode.user_id == user.id,
            OneTimeCode.purpose == purpose,
            OneTimeCode.consumed_at.is_(None),
        )
    ).all()

    for old_code in previous_codes:
        old_code.consumed_at = now

    code = generate_otp()

    db.add(
        OneTimeCode(
            user_id=user.id,
            purpose=purpose,
            code_hash=hash_otp(code),
            expires_at=now + timedelta(
                minutes=settings.otp_ttl_minutes
            ),
        )
    )

    return code


def check_code(
    db: Session,
    user: User,
    purpose: str,
    code: str,
) -> bool:
    """Validate the newest unused code and consume it on success."""
    now = utc_now()

    stored_code = db.scalar(
        select(OneTimeCode)
        .where(
            OneTimeCode.user_id == user.id,
            OneTimeCode.purpose == purpose,
            OneTimeCode.consumed_at.is_(None),
        )
        .order_by(OneTimeCode.created_at.desc())
        .with_for_update()
    )

    if stored_code is None:
        return False

    if stored_code.expires_at <= now:
        stored_code.consumed_at = now
        return False

    if stored_code.attempts >= settings.otp_max_attempts:
        stored_code.consumed_at = now
        return False

    stored_code.attempts += 1

    if not hmac.compare_digest(
        stored_code.code_hash,
        hash_otp(code),
    ):
        return False

    stored_code.consumed_at = now
    return True


def create_session(
    db: Session,
    user: User,
    ip=None,
    user_agent=None,
):
    """Create a device session and issue its two tokens."""
    session_id = uuid.uuid4()
    secret = secrets.token_urlsafe(48)

    refresh_token = f"{session_id}.{secret}"

    auth_session = AuthSession(
        id=session_id,
        user_id=user.id,
        refresh_token_hash=hash_token(secret),
        expires_at=utc_now() + timedelta(
            days=settings.refresh_token_days
        ),
        ip=ip,
        user_agent=user_agent,
    )

    db.add(auth_session)
    db.flush()

    access_token = create_access_token(
        user_id=str(user.id),
        session_id=str(session_id),
        role=user.role,
    )

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
        "user": UserOut.model_validate(user),
    }


def register_user(
    db: Session,
    data,
    ip=None,
    user_agent=None,
):
    email = str(data.email).lower()

    user = db.scalar(
        select(User)
        .where(User.email == email)
        .with_for_update()
    )

    if user and user.email_verified_at is not None:
        hash_password(data.password)
        record_audit(
            db, "signup_existing_email", user.id, ip, user_agent
        )
        queue_email(
            db,
            EmailMessage(
                email,
                "You already have a PaySplit account",
                "<p>An account already exists. Please sign in or reset your password.</p>",
                "An account already exists. Please sign in or reset your password.",
            ),
        )
        db.commit()

        return {
            "message": "Check your email for a verification code."
        }

    if user is None:
        user = User(
            first_name=data.first_name,
            last_name=data.last_name,
            email=email,
            password_hash=hash_password(data.password),
        )
        db.add(user)

    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return {
            "message": "Check your email for a verification code."
        }

    code = issue_code(db, user, "verify_email")

    record_audit(db, "signup", user.id, ip, user_agent)
    queue_code(
        db,
        EmailMessage(
            email,
            "Your PaySplit verification code",
            f"<p>Your verification code is <strong>{code}</strong>.</p>",
            f"Your PaySplit verification code is {code}.",
        ),
    )
    db.commit()

    return {
        "message": "Check your email for a verification code."
    }


def verify_email(
    db: Session,
    email: str,
    code: str,
    ip=None,
    user_agent=None,
):
    user = db.scalar(
        select(User)
        .where(User.email == email.lower())
        .with_for_update()
    )

    if (
        user is None
        or user.email_verified_at is not None
        or not check_code(db, user, "verify_email", code)
    ):
        db.commit()
        raise AppError(
            400,
            "invalid_code",
            "The verification code is invalid or expired.",
        )

    user.email_verified_at = utc_now()

    tokens = create_session(db, user, ip, user_agent)

    record_audit(
        db, "email_verified", user.id, ip, user_agent
    )
    queue_email(
        db,
        EmailMessage(
            user.email,
            "Welcome to PaySplit",
            "<p>Your email has been verified. Welcome to PaySplit!</p>",
            "Your email has been verified. Welcome to PaySplit!",
        ),
    )
    db.commit()

    return tokens


def resend_verification_code(
    db: Session,
    email: str,
    ip=None,
    user_agent=None,
):
    user = db.scalar(
        select(User).where(User.email == email.lower())
    )

    if user is not None and user.email_verified_at is None:
        code = issue_code(db, user, "verify_email")

        record_audit(
            db,
            "verification_code_resent",
            user.id,
            ip,
            user_agent,
        )
        queue_code(
            db,
            EmailMessage(
                user.email,
                "Your PaySplit verification code",
                f"<p>Your new code is <strong>{code}</strong>.</p>",
                f"Your new verification code is {code}.",
            ),
        )
        db.commit()

    return {
        "message": "If the account exists and needs verification, a code will be sent."
    }


def login_user(
    db: Session,
    email: str,
    password: str,
    ip=None,
    user_agent=None,
):
    user = db.scalar(
        select(User).where(User.email == email.lower())
    )

    if user is None:
        verify_password(password, DUMMY_PASSWORD_HASH)
        raise AppError(
            401,
            "invalid_credentials",
            "Email or password is incorrect.",
        )

    now = utc_now()

    if user.locked_until and user.locked_until > now:
        record_audit(
            db,
            "login_blocked_locked",
            user.id,
            ip,
            user_agent,
        )
        db.commit()

        raise AppError(
            401,
            "invalid_credentials",
            "Email or password is incorrect.",
        )

    verified, updated_hash = verify_password(
        password,
        user.password_hash,
    )

    if not verified or not user.is_active:
        user.failed_login_attempts += 1

        record_audit(
            db, "login_failed", user.id, ip, user_agent
        )

        locked = False

        if user.failed_login_attempts >= settings.login_max_failures:
            user.locked_until = now + timedelta(
                minutes=settings.lockout_minutes
            )
            user.failed_login_attempts = 0
            locked = True

            record_audit(
                db, "account_locked", user.id, ip, user_agent
            )

        if locked:
            queue_email(
                db,
                EmailMessage(
                    user.email,
                    "PaySplit sign-in paused",
                    "<p>Sign-in to your account has been temporarily paused.</p>",
                    "Sign-in to your PaySplit account has been temporarily paused.",
                ),
            )

        db.commit()

        raise AppError(
            401,
            "invalid_credentials",
            "Email or password is incorrect.",
        )

    if updated_hash:
        user.password_hash = updated_hash

    if user.email_verified_at is None:
        db.commit()
        raise AppError(
            403,
            "email_not_verified",
            "Please verify your email before signing in.",
        )

    user.failed_login_attempts = 0
    user.locked_until = None

    tokens = create_session(db, user, ip, user_agent)

    record_audit(
        db, "login_succeeded", user.id, ip, user_agent
    )
    db.commit()

    return tokens


def refresh_session(db: Session, refresh_token: str):
    session_id_text, separator, secret = refresh_token.partition(".")

    if not separator or not secret:
        raise AppError(
            401,
            "invalid_refresh_token",
            "Refresh token is invalid.",
        )

    try:
        session_id = uuid.UUID(session_id_text)
    except ValueError:
        raise AppError(
            401,
            "invalid_refresh_token",
            "Refresh token is invalid.",
        )

    auth_session = db.scalar(
        select(AuthSession)
        .where(AuthSession.id == session_id)
        .with_for_update()
    )

    if auth_session is None:
        raise AppError(
            401,
            "invalid_refresh_token",
            "Refresh token is invalid.",
        )

    if not hmac.compare_digest(
        auth_session.refresh_token_hash,
        hash_token(secret),
    ):
        raise AppError(
            401,
            "invalid_refresh_token",
            "Refresh token is invalid.",
        )

    now = utc_now()

    if (
        auth_session.revoked_at is not None
        or auth_session.expires_at <= now
    ):
        raise AppError(
            401,
            "invalid_refresh_token",
            "Refresh token is invalid.",
        )

    user = db.get(User, auth_session.user_id)

    if user is None or not user.is_active:
        raise AppError(
            401,
            "invalid_refresh_token",
            "Refresh token is invalid.",
        )

    new_secret = secrets.token_urlsafe(48)
    new_refresh_token = f"{auth_session.id}.{new_secret}"

    auth_session.refresh_token_hash = hash_token(new_secret)
    auth_session.last_used_at = now

    access_token = create_access_token(
        user_id=str(user.id),
        session_id=str(auth_session.id),
        role=user.role,
    )

    db.commit()

    return {
        "access_token": access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
        "user": UserOut.model_validate(user),
    }


def logout_user(db: Session, refresh_token: str):
    session_id_text, separator, secret = refresh_token.partition(".")

    if separator and secret:
        try:
            session_id = uuid.UUID(session_id_text)
        except ValueError:
            session_id = None

        if session_id is not None:
            auth_session = db.scalar(
                select(AuthSession)
                .where(AuthSession.id == session_id)
                .with_for_update()
            )

            if (
                auth_session is not None
                and auth_session.revoked_at is None
                and hmac.compare_digest(
                    auth_session.refresh_token_hash,
                    hash_token(secret),
                )
            ):
                auth_session.revoked_at = utc_now()

                record_audit(
                    db,
                    "logout",
                    auth_session.user_id,
                    auth_session.ip,
                    auth_session.user_agent,
                )

    db.commit()


def forgot_password(
    db: Session,
    email: str,
    ip=None,
    user_agent=None,
):
    user = db.scalar(
        select(User).where(User.email == email.lower())
    )

    if user is not None and user.is_active:
        code = issue_code(db, user, "reset_password")

        record_audit(
            db,
            "password_reset_requested",
            user.id,
            ip,
            user_agent,
        )
        queue_code(
            db,
            EmailMessage(
                user.email,
                "Reset your PaySplit password",
                f"<p>Your password reset code is <strong>{code}</strong>.</p>",
                f"Your password reset code is {code}.",
            ),
        )
        db.commit()

    return {
        "message": "If the account exists, password reset instructions will be sent."
    }


def reset_password(
    db: Session,
    email: str,
    code: str,
    new_password: str,
    ip=None,
    user_agent=None,
):
    user = db.scalar(
        select(User)
        .where(User.email == email.lower())
        .with_for_update()
    )

    if (
        user is None
        or not check_code(db, user, "reset_password", code)
    ):
        db.commit()
        raise AppError(
            400,
            "invalid_code",
            "The password reset code is invalid or expired.",
        )

    user.password_hash = hash_password(new_password)
    user.password_changed_at = utc_now()
    user.failed_login_attempts = 0
    user.locked_until = None

    if user.email_verified_at is None:
        user.email_verified_at = utc_now()

    sessions = db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        )
    ).all()

    now = utc_now()

    for auth_session in sessions:
        auth_session.revoked_at = now

    record_audit(
        db,
        "password_reset_completed",
        user.id,
        ip,
        user_agent,
    )
    password_changed(db, user)
    queue_email(
        db,
        EmailMessage(
            user.email,
            "Your PaySplit password was changed",
            "<p>Your password has been changed successfully.</p>",
            "Your PaySplit password has been changed.",
        ),
    )
    db.commit()


def change_password(
    db: Session,
    user: User,
    current_session_id,
    current_password: str,
    new_password: str,
    ip=None,
    user_agent=None,
):
    verified, _ = verify_password(
        current_password,
        user.password_hash,
    )

    if not verified:
        record_audit(
            db,
            "password_change_failed",
            user.id,
            ip,
            user_agent,
        )
        db.commit()

        raise AppError(
            400,
            "invalid_current_password",
            "Current password is incorrect.",
        )

    user.password_hash = hash_password(new_password)
    user.password_changed_at = utc_now()

    current_session_id = uuid.UUID(str(current_session_id))

    other_sessions = db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == user.id,
            AuthSession.id != current_session_id,
            AuthSession.revoked_at.is_(None),
        )
    ).all()

    now = utc_now()

    for auth_session in other_sessions:
        auth_session.revoked_at = now

    record_audit(
        db,
        "password_changed",
        user.id,
        ip,
        user_agent,
    )
    password_changed(db, user)
    queue_email(
        db,
        EmailMessage(
            user.email,
            "Your PaySplit password was changed",
            "<p>Your password has been changed successfully.</p>",
            "Your PaySplit password has been changed.",
        ),
    )
    db.commit()
