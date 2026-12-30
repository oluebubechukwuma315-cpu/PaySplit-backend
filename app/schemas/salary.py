from datetime import date

from pydantic import BaseModel, Field, field_validator


class CollectionAccountOut(BaseModel):
    # not_created, pending, active, failed
    status: str
    account_number: str | None
    account_name: str | None
    bank_name: str | None


class SalaryProfileRequest(BaseModel):
    employer: str | None = Field(default=None, max_length=120)
    # Kobo, up to ₦10 billion.
    monthly_salary: int | None = Field(default=None, gt=0, le=10**12)
    payday: int = Field(ge=1, le=31)

    @field_validator("employer")
    @classmethod
    def empty_employer_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class SalaryProfileOut(BaseModel):
    employer: str | None
    monthly_salary: int | None
    payday: int | None
    next_expected_date: date | None
    # not_set, expected, awaited
    salary_status: str


class DevPayInRequest(BaseModel):
    amount: int = Field(gt=0, le=10**12)


class DevPayInOut(BaseModel):
    reference: str
    amount: int
