from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field

from app.schemas.common import CleanText, PatchRequest, empty_is_none
from app.schemas.split_rule import SplitRuleBriefOut

WalletCategory = Literal[
    "savings",
    "emergency",
    "rent",
    "bills",
    "education",
    "travel",
    "investment",
    "other",
]
AccentColor = Literal["green", "orange", "purple", "blue"]

WalletName = Annotated[CleanText, Field(min_length=1, max_length=60)]
Description = Annotated[
    Annotated[CleanText, Field(max_length=200)] | None,
    AfterValidator(empty_is_none),
]
# Kobo, up to ₦10 billion.
Amount = Annotated[int, Field(gt=0, le=10**12)]


class WalletCreateRequest(BaseModel):
    name: WalletName
    category: WalletCategory
    accent_color: AccentColor
    target_amount: Amount | None = None
    description: Description = None


class WalletUpdateRequest(PatchRequest):
    required_fields = frozenset({"name", "category", "accent_color"})

    name: WalletName | None = None
    category: WalletCategory | None = None
    accent_color: AccentColor | None = None
    target_amount: Amount | None = None
    description: Description = None


class MoveRequest(BaseModel):
    amount: Amount


class WalletOut(BaseModel):
    id: UUID
    name: str
    category: str
    accent_color: str
    description: str | None
    balance: int
    target_amount: int | None
    # 0 to 100, or null without a target.
    progress_percent: int | None
    created_at: datetime


class WalletDetailOut(WalletOut):
    total_allocated: int
    total_moved_back: int
    rule: SplitRuleBriefOut | None
