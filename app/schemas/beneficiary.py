from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.schemas.common import CleanText, PatchRequest, empty_is_none
from app.schemas.split_rule import SplitRuleBriefOut

BeneficiaryCategory = Literal[
    "family",
    "personal",
    "rent",
    "utilities",
    "education",
    "bills",
    "other",
]

BankCode = Annotated[str, Field(pattern=r"^[0-9A-Za-z]{1,10}$")]
AccountNumber = Annotated[str, Field(pattern=r"^[0-9]{10}$")]
OptionalText = Annotated[
    Annotated[CleanText, Field(max_length=100)] | None,
    AfterValidator(empty_is_none),
]


class BankOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    name: str


class AccountLookupRequest(BaseModel):
    bank_code: BankCode
    account_number: AccountNumber


class AccountLookupOut(BaseModel):
    account_name: str


class BeneficiaryCreateRequest(AccountLookupRequest):
    category: BeneficiaryCategory
    # Empty means "use the name on the bank account".
    name: OptionalText = None
    narration: OptionalText = None


class BeneficiaryUpdateRequest(PatchRequest):
    required_fields = frozenset({"bank_code", "account_number", "category"})

    bank_code: BankCode | None = None
    account_number: AccountNumber | None = None
    category: BeneficiaryCategory | None = None
    name: OptionalText = None
    narration: OptionalText = None


class BeneficiaryOut(BaseModel):
    """For lists. The full account number is only in the detail."""

    id: UUID
    name: str
    category: str
    bank_code: str
    bank_name: str
    account_name: str
    account_number_masked: str
    narration: str | None
    # When salary is expected, if there's an active rule.
    next_split_date: date | None
    created_at: datetime


class BeneficiaryDetailOut(BeneficiaryOut):
    account_number: str
    rule: SplitRuleBriefOut | None
