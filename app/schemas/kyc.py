from typing import Literal

from pydantic import BaseModel


class KycLimitsOut(BaseModel):
    single_transfer_limit: int
    daily_outgoing_limit: int


class KycStatusOut(BaseModel):
    status: str
    next_step: str
    id_type: str | None
    id_number_masked: str | None
    failure_reason: str | None
    attempts_left: int
    tier: int
    limits: KycLimitsOut


class KycSessionOut(KycStatusOut):
    verification_url: str


class KycReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
