"""Declarative base, naming convention and shared column mixins."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, MetaData
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from backend.app.utils.dates import utcnow


class Base(DeclarativeBase):
    """Base class. Explicit constraint names keep Alembic portable."""

    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class TimestampMixin:
    """Created/updated timestamps in naive UTC."""

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class OrgScopedMixin:
    """Adds the tenant key.

    Foreign keys use NO ACTION on purpose: SQL Server rejects schemas with
    multiple cascade paths, and financial data must never vanish by cascade.
    """

    @declared_attr
    def organization_id(cls) -> Mapped[int]:
        return mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
