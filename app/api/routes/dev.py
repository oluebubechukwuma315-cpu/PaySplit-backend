from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, EmailStr

from app.core.config import settings
from app.integrations.email import send_email

router = APIRouter(prefix="/dev", tags=["dev"])


class TestEmailRequest(BaseModel):
    to: EmailStr


@router.post("/test-email", status_code=202)
def send_test_email(body: TestEmailRequest, background: BackgroundTasks):
    """Setup check only. Disabled outside local so it can't be abused in production."""
    if settings.app_env != "local":
        raise HTTPException(status_code=404)
    background.add_task(
        send_email,
        to=body.to,
        subject="PaySplit email setup works",
        html="<p>If you can read this, email sending is wired up.</p>",
        text="If you can read this, email sending is wired up.",
    )
    return {"queued": True}
