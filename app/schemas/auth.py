
import re
from datetime import datetime
from typing import Literal
from uuid import UUID

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    ValidationInfo,
    field_validator,
)

from app.core.config import settings


def validate_password(value: str, email: str = "") -> str:
    if not 8 <= len(value) <= 128:
        raise ValueError("Password must be between 8 and 128 characters.")

    if not re.search(r"[A-Za-z]", value):
        raise ValueError("Password must contain at least one letter.")

    if not re.search(r"[0-9]", value):
        raise ValueError("Password must contain at least one number.")

    if email and value.lower() == email.lower():
        raise ValueError("Password cannot be the same as your email.")

    return value


class RegisterRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str
    confirm_password: str

    @field_validator("first_name", "last_name")
    @classmethod
    def clean_names(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank.")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).lower()

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str, info: ValidationInfo) -> str:
        return validate_password(value, str(info.data.get("email", "")))

    @field_validator("confirm_password")
    @classmethod
    def passwords_match(cls, value: str, info: ValidationInfo) -> str:
        if value != info.data.get("password"):
            raise ValueError("Passwords do not match.")
        return value


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str = Field(
        pattern=rf"^\d{{{settings.otp_length}}}$"
    )

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).lower()


class ResendCodeRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).lower()


class LoginRequest(BaseModel):
    email: EmailStr
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).lower()


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).lower()


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: str = Field(
        pattern=rf"^\d{{{settings.otp_length}}}$"
    )
    new_password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).lower()

    @field_validator("new_password")
    @classmethod
    def check_password(cls, value: str, info: ValidationInfo) -> str:
        return validate_password(value, str(info.data.get("email", "")))


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def check_password(cls, value: str) -> str:
        return validate_password(value)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    first_name: str
    last_name: str
    email: EmailStr
    role: str
    email_verified_at: datetime | None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = settings.access_token_minutes * 60
    user: UserOut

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
            raise ValueError("Invalid phone number.")

        if not phonenumbers.is_valid_number_for_region(phone, country):
            raise ValueError("Invalid Nigerian phone number.")

        return phonenumbers.format_number(
            phone,
            PhoneNumberFormat.E164,
        )


class ProfileOut(BaseModel):
    country: str | None
    phone_number: str | None