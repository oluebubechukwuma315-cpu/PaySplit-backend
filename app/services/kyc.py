
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime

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
from app.models.kyc_verification import KycVerification
from app.models.user import User
from app.services.auth import record_audit, safe_send_email

logger = logging.getLogger(__name__)


# ---------------------------------------------------------
# GENERAL HELPERS
# ---------------------------------------------------------

def utc_now():
    return datetime.now(UTC)


def get_or_create_kyc(
    db: Session,
    user_id: uuid.UUID,
) -> KycVerification:
    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user_id)
        .with_for_update()
    )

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

    if status == "action_required":
        if verification.attempts >= settings.kyc_max_attempts:
            return "contact_support"
        return "start_verification"

    if status == "pending_review":
        return "wait_for_review"

    if status == "approved":
        return "setup_checklist"

    if status == "rejected":
        return "contact_support"

    if status == "reverification_required":
        return "start_verification"

    return "contact_support"


def build_kyc_status(
    verification: KycVerification,
    user: User,
) -> dict:
    approved = verification.status == "approved"

    return {
        "status": verification.status,
        "next_step": get_next_step(verification, user),
        "id_type": verification.id_type,
        "id_number_masked": (
            f"****{verification.id_last4}"
            if verification.id_last4 else None
        ),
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
    try:
        verification = get_or_create_kyc(db, user.id)
        response = build_kyc_status(verification, user)
        db.commit()
        return response
    except Exception:
        db.rollback()
        raise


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


def provider_unavailable(db: Session):
    db.rollback()

    raise AppError(
        503,
        "kyc_provider_unavailable",
        "Identity verification is temporarily unavailable. Please try again.",
    )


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

    verification = get_or_create_kyc(db, user.id)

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

    if (
        verification.status == "action_required"
        and verification.attempts >= settings.kyc_max_attempts
    ):
        raise AppError(
            403,
            "kyc_attempts_exhausted",
            "You have reached the maximum number of verification attempts.",
        )

    reference = f"psv_{secrets.token_hex(12)}"

    try:
        provider = get_kyc_provider()

        session = provider.start_verification(
            reference=reference,
            first_name=user.first_name,
            last_name=user.last_name,
            user_ref=str(user.id),
        )

    except KycProviderError:
        logger.exception("KYC provider could not start a session")
        provider_unavailable(db)

    except Exception:
        logger.exception("Unexpected error starting KYC session")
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

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(verification)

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
) -> dict:
    if result is None:
        return build_kyc_status(verification, user)

    verification.provider_status = result.provider_status

    provider_status = (result.provider_status or "").casefold()

    # Verification is still running.
    if provider_status in {"ongoing", "pending", "processing"}:
        return build_kyc_status(verification, user)

    # User abandoned the hosted verification.
    if provider_status in {"abandoned", "cancelled", "canceled"}:
        verification.status = "action_required"
        verification.failure_reason = "verification_abandoned"

        return build_kyc_status(verification, user)

    # Only completed results should proceed to identity checks.
    if provider_status != "completed":
        return build_kyc_status(verification, user)

    # Provider reports a failed verification check.
    if not result.passed:
        verification.attempts += 1
        verification.failure_reason = (
            f"{result.failed_step}_failed"
            if result.failed_step
            else "verification_failed"
        )

        if verification.attempts >= settings.kyc_max_attempts:
            verification.status = "rejected"

            record_audit(
                db,
                action="kyc_rejected",
                user_id=user.id,
            )

            safe_send_email(
                user.email,
                "We couldn't verify your identity",
                "<p>We couldn't verify your identity. Please contact PaySplit support.</p>",
                "We couldn't verify your identity. Please contact PaySplit support.",
            )

        else:
            verification.status = "action_required"

        return build_kyc_status(verification, user)

    # A successful provider result must contain government identity data.
    if (
        not result.id_number
        or not result.first_name
        or not result.last_name
    ):
        verification.status = "action_required"
        verification.failure_reason = "identity_data_missing"

        return build_kyc_status(verification, user)

    # Calculate the identity hash without storing the full identity number.
    identity_hash = hash_identity_number(result.id_number)

    verification.id_type = result.id_type
    verification.id_number_hash = identity_hash
    verification.id_last4 = result.id_number[-4:]
    verification.legal_first_name = result.first_name
    verification.legal_last_name = result.last_name

    # Check whether another approved account already uses this identity.
    existing_approved_identity = db.scalar(
        select(KycVerification.id).where(
            KycVerification.id_number_hash == identity_hash,
            KycVerification.status == "approved",
            KycVerification.user_id != user.id,
        )
    )

    if existing_approved_identity is not None:
        verification.attempts += 1
        verification.failure_reason = "identity_in_use"

        if verification.attempts >= settings.kyc_max_attempts:
            verification.status = "rejected"

            record_audit(
                db,
                action="kyc_rejected",
                user_id=user.id,
            )

            safe_send_email(
                user.email,
                "We couldn't verify your identity",
                "<p>We couldn't verify your identity. Please contact PaySplit support.</p>",
                "We couldn't verify your identity. Please contact PaySplit support.",
            )

        else:
            verification.status = "action_required"

        return build_kyc_status(verification, user)

    # Compare account names with government-record names.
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

        return build_kyc_status(verification, user)

    # Identity approved.
    verification.status = "approved"
    verification.failure_reason = None
    verification.approved_at = utc_now()

    record_audit(
        db,
        action="kyc_approved",
        user_id=user.id,
    )

    safe_send_email(
        user.email,
        "Your identity is verified",
        "<p>Your identity has been successfully verified. You can now continue setting up your PaySplit account.</p>",
        "Your identity has been successfully verified. You can now continue setting up your PaySplit account.",
    )

    return build_kyc_status(verification, user)


# ---------------------------------------------------------
# HANDLE UNIQUE IDENTITY COLLISION
# ---------------------------------------------------------

def handle_identity_collision(
    db: Session,
    user: User,
) -> dict:
    db.rollback()

    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user.id)
        .with_for_update()
    )

    if verification is None:
        raise AppError(
            409,
            "identity_in_use",
            "This identity is already associated with another account.",
        )

    verification.attempts += 1
    verification.status = (
        "rejected"
        if verification.attempts >= settings.kyc_max_attempts
        else "action_required"
    )
    verification.failure_reason = "identity_in_use"

    if verification.status == "rejected":
        record_audit(
            db,
            action="kyc_rejected",
            user_id=user.id,
        )

        safe_send_email(
            user.email,
            "We couldn't verify your identity",
            "<p>We couldn't verify your identity. Please contact PaySplit support.</p>",
            "We couldn't verify your identity. Please contact PaySplit support.",
        )

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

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

    reference = verification.reference

    try:
        provider = get_kyc_provider()
        result = provider.get_result(reference)

    except KycProviderError:
        logger.exception("KYC provider result request failed")
        provider_unavailable(db)

    except Exception:
        logger.exception("Unexpected error fetching KYC result")
        provider_unavailable(db)

    try:
        response = apply_result(
            db,
            verification,
            user,
            result,
        )

        db.commit()
        db.refresh(verification)

        return response

    except IntegrityError:
        return handle_identity_collision(db, user)

    except Exception:
        db.rollback()
        raise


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
# WEBHOOK RESULT PROCESSING
# ---------------------------------------------------------

def process_kyc_webhook(
    db: Session,
    reference: str,
) -> dict:
    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.reference == reference)
        .with_for_update()
    )

    # Unknown or superseded references are ignored.
    if (
        verification is None
        or verification.status != "in_progress"
    ):
        return {"ok": True}

    user = db.get(User, verification.user_id)

    if user is None:
        return {"ok": True}

    process_verification_result(
        db,
        verification,
        user,
    )

    return {"ok": True}
