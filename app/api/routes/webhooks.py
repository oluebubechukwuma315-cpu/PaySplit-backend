from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool

from app.api.deps import DbSession
from app.services.kyc import handle_dojah_webhook
from app.services.paystack_webhook import handle_paystack_webhook

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/dojah")
async def dojah_webhook(
    request: Request,
    db: DbSession,
):
    # Read the raw bytes: the signature covers them exactly.
    raw_body = await request.body()
    signature = request.headers.get("x-dojah-signature")

    await run_in_threadpool(
        handle_dojah_webhook,
        db,
        raw_body,
        signature,
    )

    return {"ok": True}


@router.post("/paystack")
async def paystack_webhook(
    request: Request,
    db: DbSession,
):
    raw_body = await request.body()

    await run_in_threadpool(
        handle_paystack_webhook,
        db,
        raw_body,
        request.headers.get("paystack-signature"),
        request.headers.get("x-paystack-signature"),
    )

    return {"ok": True}
