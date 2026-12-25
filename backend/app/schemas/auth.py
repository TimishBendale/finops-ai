"""Authentication, user and organization schemas."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, model_validator

from backend.app.core.permissions import Role
from backend.app.core.security import password_problems
from backend.app.schemas.common import Lines, OrmModel, Percent, Text


def _check_password(value: str) -> str:
    problems = password_problems(value)
    if problems:
        raise ValueError("Password must " + ", ".join(problems) + ".")
    return value


NewPassword = Annotated[str, Field(max_length=128), AfterValidator(_check_password)]


class RegisterRequest(BaseModel):
    """Self-registration. ``extra=forbid`` rejects attempts to send a role."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    full_name: Text(150, 1)
    password: NewPassword
    invite_code: Text(64, 8)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(OrmModel):
    id: int
    email: str
    full_name: str
    role: Role
    is_active: bool
    organization_id: int
    last_login_at: datetime | None
    created_at: datetime


class ProfileOut(UserOut):
    organization_name: str
    currency_code: str
    permissions: list[str]


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_at: datetime
    resume_token: str | None = None
    resume_expires_at: datetime | None = None
    user: ProfileOut


class ResumeRequest(BaseModel):
    resume_token: str = Field(min_length=20, max_length=128)


class ProfileUpdate(BaseModel):
    full_name: Text(150, 1)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: NewPassword


class SessionOut(OrmModel):
    id: int
    created_at: datetime
    expires_at: datetime
    is_current: bool = False


class UserCreate(BaseModel):
    """Used by admins, who may assign any role."""

    email: EmailStr
    full_name: Text(150, 1)
    password: NewPassword
    role: Role = Role.VIEWER


class UserUpdate(BaseModel):
    full_name: Text(150, 1) | None = None
    role: Role | None = None
    is_active: bool | None = None


class HealthWeights(BaseModel):
    """Importance of each health score factor. Only the proportions matter."""

    model_config = ConfigDict(extra="forbid")

    collection_rate: int = Field(ge=0, le=100)
    overdue_ratio: int = Field(ge=0, le=100)
    cash_flow_stability: int = Field(ge=0, le=100)
    expense_trend: int = Field(ge=0, le=100)
    customer_concentration: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _some_weight(self) -> HealthWeights:
        if not any(self.model_dump().values()):
            raise ValueError("At least one health score factor needs a weight above zero.")
        return self


class SettingsOut(OrmModel):
    organization_name: str
    currency_code: str
    currency_locked: bool = False
    address: str
    contact_email: str
    default_tax_rate: Decimal
    default_payment_terms_days: int
    fiscal_year_start_month: int
    opening_cash_balance: Decimal
    low_cash_threshold: Decimal
    health_weights: HealthWeights
    require_second_approver: bool = False
    payment_instructions: str = ""
    invite_code: str | None = None


class SettingsUpdate(BaseModel):
    currency_code: str = Field(pattern=r"^[A-Z]{3}$")
    address: Text(400) = ""
    contact_email: EmailStr | None = None
    default_tax_rate: Percent
    default_payment_terms_days: int = Field(ge=0, le=365)
    fiscal_year_start_month: int = Field(ge=1, le=12)
    opening_cash_balance: Decimal = Field(max_digits=15, decimal_places=2)
    low_cash_threshold: Decimal = Field(ge=0, max_digits=15, decimal_places=2)
    health_weights: HealthWeights | None = None  # None keeps the current weights
    require_second_approver: bool | None = None  # None keeps the current rule
    payment_instructions: Lines(600) | None = None  # None keeps the current text
