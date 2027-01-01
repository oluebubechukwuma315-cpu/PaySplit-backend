from datetime import date
from typing import Annotated, ClassVar

from pydantic import AfterValidator, BaseModel, Field, model_validator


def refuse_null_bytes(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Text contains a character we can't store.")
    return value.strip()


def empty_is_none(value: str | None) -> str | None:
    return value or None


# Text from users. Trimmed, and safe for Postgres.
CleanText = Annotated[str, AfterValidator(refuse_null_bytes)]


# Years like 1 or 9999 break when we convert them to UTC.
Day = Annotated[
    date,
    Field(ge=date(2000, 1, 1), le=date(2100, 12, 31)),
]


class Page[T](BaseModel):
    items: list[T]
    page: int
    page_size: int
    total: int


class PatchRequest(BaseModel):
    """A field that's left out doesn't change. Sending null clears it."""

    # Fields that must always have a value.
    required_fields: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def refuse_clearing_required_fields(self):
        for field in self.required_fields & self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} can't be empty.")
        return self
