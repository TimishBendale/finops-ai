"""Shared schema building blocks."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Generic, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from backend.app.utils.dates import plausible
from backend.app.utils.money import money
from backend.app.utils.text import clean_text

T = TypeVar("T")

# More than two decimals is an error; fewer are padded, so 50 becomes 50.00.
Money = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2), AfterValidator(money)]
PositiveMoney = Annotated[Decimal, Field(gt=0, max_digits=15, decimal_places=2), AfterValidator(money)]
Percent = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]


# Ids are 32-bit integers in the database; a larger number is invalid input, not a server error.
RecordId = Annotated[int, Field(ge=1, le=2_147_483_647)]

BusinessDate = Annotated[date, AfterValidator(plausible)]
CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
ExchangeRate = Annotated[Decimal, Field(gt=0, le=1_000_000, max_digits=13, decimal_places=6)]


def Text(max_length: int, min_length: int = 0):  # noqa: N802 - reads like a type
    """A trimmed string stripped of control characters."""
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length),
        AfterValidator(lambda value: clean_text(value, max_length)),
    ]


def Lines(max_length: int):  # noqa: N802 - reads like a type
    """Like ``Text``, but line breaks are kept and empty lines dropped."""

    def clean(value: str) -> str:
        lines = (clean_text(line, max_length) for line in value.splitlines())
        return "\n".join(line for line in lines if line)

    return Annotated[str, StringConstraints(max_length=max_length), AfterValidator(clean)]


class OrmModel(BaseModel):
    """Response model readable from ORM objects."""

    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):
    """A page of results."""

    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int


class Message(BaseModel):
    """Simple confirmation."""

    message: str


class ErrorBody(BaseModel):
    """Error envelope returned by every failing endpoint."""

    code: str
    message: str
    details: list[dict] | None = None
