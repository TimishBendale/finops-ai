"""Organizations, settings, users and sessions."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Unicode,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.permissions import Role
from backend.app.database.base import Base, OrgScopedMixin, TimestampMixin
from backend.app.models.enums import sql_in
from backend.app.utils.dates import utcnow


class Organization(TimestampMixin, Base):
    """A tenant. Every financial record belongs to exactly one."""

    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(200), unique=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)

    settings: Mapped[OrganizationSettings] = relationship(back_populates="organization", uselist=False)


class OrganizationSettings(TimestampMixin, Base):
    """Per-tenant preferences and forecasting parameters."""

    __tablename__ = "organization_settings"
    __table_args__ = (
        CheckConstraint("default_tax_rate BETWEEN 0 AND 100", name="tax_rate"),
        CheckConstraint("fiscal_year_start_month BETWEEN 1 AND 12", name="fiscal_month"),
        CheckConstraint("default_payment_terms_days BETWEEN 0 AND 365", name="terms"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), unique=True)
    currency_code: Mapped[str] = mapped_column(String(3), default="USD")
    address: Mapped[str] = mapped_column(Unicode(400), default="")
    contact_email: Mapped[str] = mapped_column(Unicode(254), default="")
    default_tax_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    default_payment_terms_days: Mapped[int] = mapped_column(Integer, default=30)
    fiscal_year_start_month: Mapped[int] = mapped_column(Integer, default=1)
    opening_cash_balance: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    low_cash_threshold: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    # Weights of the health score factors; empty means the application defaults.
    health_weights: Mapped[dict[str, int] | None] = mapped_column(JSON(none_as_null=True))
    # Whoever proposes a bank match cannot also approve it.
    require_second_approver: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Printed on invoices so that customers know where to pay.
    payment_instructions: Mapped[str] = mapped_column(Unicode(600), default="", server_default="")
    invite_code: Mapped[str] = mapped_column(String(64), unique=True)

    organization: Mapped[Organization] = relationship(back_populates="settings")


class User(OrgScopedMixin, TimestampMixin, Base):
    """An application user."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint(sql_in("role", Role), name="role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(Unicode(254), unique=True)
    full_name: Mapped[str] = mapped_column(Unicode(150))
    hashed_password: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20), default=Role.VIEWER.value)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    organization: Mapped[Organization] = relationship()


class UserSession(Base):
    """Server-side record of an issued JWT, which makes logout effective."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    jti: Mapped[str] = mapped_column(String(32), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Lets the browser get a new JWT after a page refresh. Only the hash is stored.
    resume_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    resume_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
