from typing import Annotated, ClassVar

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from app.schemas.common import CleanText, PatchRequest

PersonName = Annotated[CleanText, Field(min_length=1, max_length=100)]


class ProfileUpdateRequest(BaseModel):
    country: str = Field(min_length=2, max_length=2)
    phone_number: str = Field(min_length=5, max_length=30)

    @field_validator("country")
    @classmethod
    def validate_country(cls, value: str) -> str:
        value = value.strip().upper()

        if value != "NG":
            raise ValueError(
                "PaySplit currently supports Nigeria (NG) only."
            )

        return value

    @field_validator("phone_number")
    @classmethod
    def validate_phone_number(
        cls,
        value: str,
        info: ValidationInfo,
    ) -> str:
        country = info.data.get("country")

        if country != "NG":
            raise ValueError("A valid country is required.")

        try:
            phone = phonenumbers.parse(value, country)
        except NumberParseException:
            raise ValueError("Invalid phone number.") from None

        if not phonenumbers.is_valid_number_for_region(phone, country):
            raise ValueError("Invalid Nigerian phone number.")

        return phonenumbers.format_number(
            phone,
            PhoneNumberFormat.E164,
        )


class NameUpdateRequest(PatchRequest):
    required_fields: ClassVar[frozenset[str]] = frozenset(
        {"first_name", "last_name"}
    )

    first_name: PersonName | None = None
    last_name: PersonName | None = None


class ProfileOut(BaseModel):
    first_name: str
    last_name: str
    country: str | None
    phone_number: str | None
