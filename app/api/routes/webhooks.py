
import json
import logging

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool

from app.api.deps import DbSession
from app.core.config import settings
from app.integrations.kyc.dojah import signature_is_valid
from app.services.kyc import process_kyc_webhook

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/dojah")
async def dojah_webhook(
    request: Request,
    db: DbSession,
):
    raw_body = await request.body()

    signature = request.headers.get("x-dojah-signature", "")

    if not signature or not signature_is_valid(
        settings.dojah_webhook_secret,
        raw_body,
        signature,
    ):
        from app.core.errors import AppError

        raise AppError(
            401,
            "invalid_signature",
            "Webhook signature is invalid.",
        )

    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        from app.core.errors import AppError

        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook payload is invalid.",
        )

    if not isinstance(payload, dict):
        from app.core.errors import AppError

        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook payload must be an object.",
        )

    reference = payload.get("reference_id")

    if not isinstance(reference, str) or not reference:
        from app.core.errors import AppError

        raise AppError(
            400,
            "invalid_webhook_payload",
            "Webhook reference is missing.",
        )

    await run_in_threadpool(
        process_kyc_webhook,
        db,
        reference,
    )

    return {"ok": True}
