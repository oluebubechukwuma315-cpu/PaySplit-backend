from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool

from app.api.deps import DbSession
from app.services.kyc import handle_dojah_webhook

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
