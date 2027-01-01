import hashlib
import hmac
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime
from typing import Literal, NoReturn

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.integrations.kyc import get_kyc_provider
from app.integrations.kyc.base import (
    KycProviderError,
    VerificationResult,
)
from app.integrations.kyc.dojah import signature_is_valid
from app.models.kyc_verification import KycVerification
from app.models.user import User
from app.services.auth import record_audit, safe_send_email
from app.services.messages import identity_decided

logger = logging.getLogger(__name__)


# Dojah's verification_status values, lowercased.
STILL_RUNNING = {"ongoing", "pending", "processing"}
ABANDONED = {"abandoned", "cancelled", "canceled"}
FINISHED = {"completed", "failed"}

# (subject, html, text). Sent only after the database commit succeeds.
Email = tuple[str, str, str]

APPROVED_EMAIL: Email = (
    "Your identity is verified",
    "<p>Your identity has been successfully verified. "
    "You can now continue setting up your PaySplit account.</p>",
    "Your identity has been successfully verified. "
    "You can now continue setting up your PaySplit account.",
)

REJECTED_EMAIL: Email = (
    "We couldn't verify your identity",
    "<p>We couldn't verify your identity. Please contact PaySplit support.</p>",
    "We couldn't verify your identity. Please contact PaySplit support.",
)


# ---------------------------------------------------------
# GENERAL HELPERS
# ---------------------------------------------------------

def utc_now():
    return datetime.now(UTC)


def get_or_create_kyc(
    db: Session,
    user_id: uuid.UUID,
    lock: bool = False,
) -> KycVerification:
    """Load the user's KYC row, creating it on first use.

    Pass lock=True only when the caller is going to change the row.
    """
    query = select(KycVerification).where(
        KycVerification.user_id == user_id
    )

    if lock:
        query = query.with_for_update()

    verification = db.scalar(query)

    if verification is None:
        verification = KycVerification(user_id=user_id)
        db.add(verification)
        db.flush()

    return verification


def get_next_step(
    verification: KycVerification,
    user: User,
) -> str:
    status = verification.status

    if status == "not_started":
        if user.country != "NG" or not user.phone_number:
            return "complete_profile"
        return "start_verification"

    if status == "in_progress":
        return "complete_verification"

    if status in {"action_required", "reverification_required"}:
        return "start_verification"

    if status == "pending_review":
        return "wait_for_review"

    if status == "approved":
        return "setup_checklist"

    return "contact_support"


def mask_id_number(verification: KycVerification) -> str | None:
    if not verification.id_last4:
        return None
    return f"*******{verification.id_last4}"


def decided_by(verification: KycVerification) -> str | None:
    """automatic, admin, or None before there's a decision.

    A name that doesn't match is never approved automatically.
    """
    if verification.status == "approved":
        by_admin = verification.name_matches is False
    elif verification.status == "rejected":
        by_admin = verification.failure_reason == "rejected_by_review"
    else:
        return None

    return "admin" if by_admin else "automatic"


def decided_at(verification: KycVerification) -> datetime | None:
    if verification.status == "approved":
        return verification.approved_at
    if verification.status == "rejected":
        # Nothing changes this row after a rejection.
        return verification.updated_at
    return None


def build_kyc_status(
    verification: KycVerification,
    user: User,
) -> dict:
    approved = verification.status == "approved"

    return {
        "status": verification.status,
        "next_step": get_next_step(verification, user),
        "id_type": verification.id_type,
        "id_number_masked": mask_id_number(verification),
        "failure_reason": verification.failure_reason,
        "attempts_left": max(
            0,
            settings.kyc_max_attempts - verification.attempts,
        ),
        "tier": 1 if approved else 0,
        "limits": {
            "single_transfer_limit": (
                settings.tier1_single_transfer_limit
                if approved else 0
            ),
            "daily_outgoing_limit": (
                settings.tier1_daily_outgoing_limit
                if approved else 0
            ),
        },
    }


def get_kyc_status(
    db: Session,
    user: User,
) -> dict:
    verification = get_or_create_kyc(db, user.id)
    response = build_kyc_status(verification, user)
    db.commit()

    return response


def read_status(db: Session, user: User) -> str | None:
    return db.scalar(
        select(KycVerification.status).where(
            KycVerification.user_id == user.id
        )
    )


def is_kyc_approved(db: Session, user: User) -> bool:
    return read_status(db, user) == "approved"


def has_kyc_started(db: Session, user: User) -> bool:
    return read_status(db, user) not in {None, "not_started"}


def is_name_checked(db: Session, user: User) -> bool:
    """Has this name been compared with the government's record?"""
    return read_status(db, user) in {"pending_review", "approved"}


def hash_identity_number(number: str) -> str:
    value = f"bvn:{number}".encode()

    return hmac.new(
        settings.secret_key.encode("utf-8"),
        value,
        hashlib.sha256,
    ).hexdigest()


def normalize_name(name: str | None) -> str:
    return " ".join((name or "").strip().casefold().split())


def names_match(
    account_first_name: str,
    account_last_name: str,
    legal_first_name: str,
    legal_last_name: str,
) -> bool:
    account_names = sorted([
        normalize_name(account_first_name),
        normalize_name(account_last_name),
    ])

    legal_names = sorted([
        normalize_name(legal_first_name),
        normalize_name(legal_last_name),
    ])

    return account_names == legal_names


def identity_approved_elsewhere(
    db: Session,
    identity_hash: str,
    user_id: uuid.UUID,
) -> bool:
    existing = db.scalar(
        select(KycVerification.id).where(
            KycVerification.id_number_hash == identity_hash,
            KycVerification.status == "approved",
            KycVerification.user_id != user_id,
        )
    )

    return existing is not None


def provider_unavailable(db: Session) -> NoReturn:
    db.rollback()

    raise AppError(
        503,
        "kyc_provider_unavailable",
        "Identity verification is temporarily unavailable. Please try again.",
    )


def send_after_commit(user: User, email: Email | None) -> None:
    if email is not None:
        safe_send_email(user.email, *email)


def fail_verification(
    db: Session,
    verification: KycVerification,
    user: User,
    reason: str,
    count: bool = True,
) -> Email | None:
    """Record a failed session. Returns the email that is due, if any.

    count=False is for failures that aren't the user's fault
    (abandoned session, missing provider data).
    """
    verification.failure_reason = reason

    if count:
        verification.attempts += 1

    if count and verification.attempts >= settings.kyc_max_attempts:
        verification.status = "rejected"

        record_audit(
            db,
            action="kyc_rejected",
            user_id=user.id,
        )
        identity_decided(db, user, verification, approved=False)

        return REJECTED_EMAIL

    verification.status = "action_required"

    return None


# ---------------------------------------------------------
# START VERIFICATION SESSION
# ---------------------------------------------------------

def start_kyc_session(
    db: Session,
    user: User,
) -> dict:
    if user.country != "NG" or not user.phone_number:
        raise AppError(
            409,
            "profile_incomplete",
            "Complete your Nigerian profile and phone number before verification.",
        )

    verification = get_or_create_kyc(db, user.id, lock=True)

    if verification.status == "approved":
        raise AppError(
            409,
            "kyc_already_approved",
            "Your identity has already been verified.",
        )

    if verification.status == "pending_review":
        raise AppError(
            409,
            "kyc_under_review",
            "Your identity verification is under review.",
        )

    if verification.status == "rejected":
        raise AppError(
            403,
            "kyc_rejected",
            "Your identity verification has been rejected. Contact support.",
        )

    reference = f"psv_{secrets.token_hex(12)}"

    try:
        session = get_kyc_provider().start_verification(
            reference=reference,
            first_name=user.first_name,
            last_name=user.last_name,
            user_ref=str(user.id),
        )
    except KycProviderError:
        logger.exception("KYC provider could not start a session")
        provider_unavailable(db)

    verification.reference = session.reference
    verification.provider_status = None
    verification.failure_reason = None
    verification.status = "in_progress"

    record_audit(
        db,
        action="kyc_session_started",
        user_id=user.id,
    )

    db.commit()

    return {
        **build_kyc_status(verification, user),
        "verification_url": session.url,
    }


# ---------------------------------------------------------
# APPLY PROVIDER RESULT
# ---------------------------------------------------------

def apply_result(
    db: Session,
    verification: KycVerification,
    user: User,
    result: VerificationResult | None,
) -> Email | None:
    """Update the row from Dojah's result. Doesn't commit or send email.

    Returns the email that is due once the caller has committed.
    """
    if result is None:
        return None

    verification.provider_status = result.provider_status

    provider_status = (result.provider_status or "").casefold()

    # Verification is still running.
    if provider_status in STILL_RUNNING:
        return None

    # User abandoned the hosted verification. Not their fault: not counted.
    if provider_status in ABANDONED:
        return fail_verification(
            db, verification, user,
            "verification_abandoned",
            count=False,
        )

    # Never treat a status we don't know as a decision.
    if provider_status not in FINISHED:
        logger.warning(
            "Unrecognised KYC provider status: %s",
            result.provider_status,
        )
        return None

    # Completed or Failed, but a check failed.
    if not result.passed:
        return fail_verification(
            db, verification, user,
            (
                f"{result.failed_step}_failed"
                if result.failed_step
                else "verification_failed"
            ),
        )

    # A successful provider result must contain government identity data.
    if (
        not result.id_number
        or not result.first_name
        or not result.last_name
    ):
        return fail_verification(
            db, verification, user,
            "identity_data_missing",
            count=False,
        )

    # Calculate the identity hash without storing the full identity number.
    identity_hash = hash_identity_number(result.id_number)

    verification.id_type = result.id_type
    verification.id_number_hash = identity_hash
    verification.id_last4 = result.id_number[-4:]
    verification.legal_first_name = result.first_name
    verification.legal_last_name = result.last_name

    if identity_approved_elsewhere(db, identity_hash, user.id):
        return fail_verification(
            db, verification, user,
            "identity_in_use",
        )

    # Compare account names with government-record names. The user may be
    # changing theirs right now. This lock makes update_name wait, and
    # gives us the name as it is now, not as it was when we started.
    db.refresh(user, with_for_update=True)

    matched = names_match(
        user.first_name,
        user.last_name,
        result.first_name,
        result.last_name,
    )

    verification.name_matches = matched

    if not matched:
        verification.status = "pending_review"
        verification.failure_reason = None

        record_audit(
            db,
            action="kyc_pending_review",
            user_id=user.id,
        )

        return None

    # Identity approved.
    verification.status = "approved"
    verification.failure_reason = None
    verification.approved_at = utc_now()

    record_audit(
        db,
        action="kyc_approved",
        user_id=user.id,
    )
    identity_decided(db, user, verification, approved=True)

    return APPROVED_EMAIL


# ---------------------------------------------------------
# HANDLE UNIQUE IDENTITY COLLISION
# ---------------------------------------------------------

def handle_identity_collision(
    db: Session,
    user: User,
) -> dict:
    """Another account was approved with this identity a moment ago."""
    db.rollback()

    verification = get_or_create_kyc(db, user.id, lock=True)

    email = fail_verification(
        db, verification, user,
        "identity_in_use",
    )

    db.commit()
    send_after_commit(user, email)

    return build_kyc_status(verification, user)


# ---------------------------------------------------------
# FETCH AND PROCESS VERIFICATION RESULT
# ---------------------------------------------------------

def process_verification_result(
    db: Session,
    verification: KycVerification,
    user: User,
) -> dict:
    if (
        verification.status != "in_progress"
        or not verification.reference
    ):
        return build_kyc_status(verification, user)

    try:
        result = get_kyc_provider().get_result(verification.reference)
    except KycProviderError:
        logger.exception("KYC provider result request failed")
        provider_unavailable(db)

    email = apply_result(db, verification, user, result)

    try:
        db.commit()
    except IntegrityError:
        return handle_identity_collision(db, user)

    send_after_commit(user, email)

    return build_kyc_status(verification, user)


def verify_kyc(
    db: Session,
    user: User,
) -> dict:
    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user.id)
        .with_for_update()
    )

    if verification is None:
        return get_kyc_status(db, user)

    return process_verification_result(
        db,
        verification,
        user,
    )


# ---------------------------------------------------------
# WEBHOOK
# ---------------------------------------------------------

def handle_dojah_webhook(
    db: Session,
    raw_body: bytes,
    signature: str | None,
) -> None:
    """Check Dojah's signature, then fetch the result ourselves.

    Nothing in the body is trusted except the reference, which only
    tells us which row to re-check.
    """
    if not signature or not signature_is_valid(
        settings.dojah_webhook_secret,
        raw_body,
        signature,
    ):
        raise AppError(
            401,
            "invalid_signature",
            "Webhook signature is invalid.",
        )

    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook payload is invalid.",
        ) from None

    reference = (
        payload.get("reference_id")
        if isinstance(payload, dict) else None
    )

    if not isinstance(reference, str) or not reference:
        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook reference is missing.",
        )

    process_kyc_webhook(db, reference)


def process_kyc_webhook(
    db: Session,
    reference: str,
) -> None:
    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.reference == reference)
        .with_for_update()
    )

    # Unknown, superseded or already decided references are ignored.
    if (
        verification is None
        or verification.status != "in_progress"
    ):
        return

    user = db.get(User, verification.user_id)

    if user is None:
        return

    process_verification_result(
        db,
        verification,
        user,
    )


# ---------------------------------------------------------
# ADMIN REVIEW
# ---------------------------------------------------------

def review_kyc(
    db: Session,
    admin: User,
    user_id: uuid.UUID,
    decision: Literal["approve", "reject"],
) -> dict:
    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user_id)
        .with_for_update()
    )

    if (
        verification is None
        or verification.status != "pending_review"
    ):
        raise AppError(
            404,
            "kyc_review_not_found",
            "No pending KYC review was found for this user.",
        )

    user = db.get(User, user_id)

    if user is None:
        raise AppError(
            404,
            "user_not_found",
            "User not found.",
        )

    if decision == "approve":
        verification.status = "approved"
        verification.approved_at = utc_now()
        verification.failure_reason = None
        action = "kyc_approved"
        email = APPROVED_EMAIL
    else:
        verification.status = "rejected"
        verification.failure_reason = "rejected_by_review"
        action = "kyc_rejected"
        email = REJECTED_EMAIL

    record_audit(db, action=action, user_id=user.id)
    record_audit(
        db,
        action="admin_kyc_review",
        user_id=admin.id,
        details={"user_id": str(user.id), "decision": decision},
    )
    identity_decided(db, user, verification, approved=decision == "approve")

    try:
        db.commit()
    except IntegrityError:
        db.rollback()

        raise AppError(
            409,
            "identity_in_use",
            "This identity is already approved on another account.",
        ) from None

    send_after_commit(user, email)

    return build_kyc_status(verification, user)
