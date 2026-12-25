import json

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.integrations.payments.base import (
    PaymentProviderError,
    PaymentRejected,
)
from app.integrations.payments.signature import (
    new_signature_is_valid,
    old_signature_is_valid,
)
from app.services.collection_account import provider_unavailable
from app.services.payouts import check_transfer
from app.services.salary import record_salary
from app.services.splits import split_if_due


def is_from_paystack(
    raw_body: bytes,
    new_signature: str | None,
    old_signature: str | None,
) -> bool:
    if new_signature and settings.paystack_webhook_secret:
        return new_signature_is_valid(
            settings.paystack_webhook_secret,
            raw_body,
            new_signature,
        )

    # With no key set, anyone could sign with an empty one.
    if old_signature and settings.paystack_secret_key:
        return old_signature_is_valid(
            settings.paystack_secret_key,
            raw_body,
            old_signature,
        )

    return False


def handle_salary(db: Session, reference: str) -> None:
    split_if_due(db, record_salary(db, reference))


HANDLERS = {
    "charge.success": handle_salary,
    "transfer.success": check_transfer,
    "transfer.failed": check_transfer,
    "transfer.reversed": check_transfer,
}


def handle_paystack_webhook(
    db: Session,
    raw_body: bytes,
    new_signature: str | None,
    old_signature: str | None,
) -> None:
    """Check the signature, then ask Paystack ourselves.

    Nothing in the body is trusted except the reference, which only
    tells us which payment or transfer to look up.
    """
    if not is_from_paystack(raw_body, new_signature, old_signature):
        raise AppError(
            401,
            "invalid_signature",
            "Webhook signature is invalid.",
        )

    try:
        payload = json.loads(raw_body)
        event = payload["event"]
        data = payload["data"]
    except (ValueError, KeyError, TypeError):
        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook payload is invalid.",
        ) from None

    if event not in HANDLERS:
        return

    reference = data.get("reference") if isinstance(data, dict) else None

    if not isinstance(reference, str) or not 0 < len(reference) <= 100:
        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook reference is missing.",
        )

    try:
        HANDLERS[event](db, reference)
    except (PaymentProviderError, PaymentRejected):
        # Not a 200, so Paystack sends the webhook again later.
        raise provider_unavailable() from None
