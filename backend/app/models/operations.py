"""Reconciliation, AI chat, approvals, notifications and auditing."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Unicode,
    UnicodeText,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database.base import Base, OrgScopedMixin, TimestampMixin
from backend.app.models.enums import (
    ApprovalStatus,
    BankTransactionType,
    ReconciliationStatus,
    sql_in,
)
from backend.app.models.finance import Expense, Invoice, Payment, fill_currency
from backend.app.utils.dates import utcnow


class BankTransaction(OrgScopedMixin, TimestampMixin, Base):
    """One imported bank statement line."""

    __tablename__ = "bank_transactions"
    __table_args__ = (
        UniqueConstraint("organization_id", "external_id"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint(sql_in("transaction_type", BankTransactionType), name="type"),
        CheckConstraint(sql_in("status", ReconciliationStatus), name="status"),
        Index("ix_bank_transactions_organization_id_status", "organization_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str] = mapped_column(Unicode(100))
    transaction_date: Mapped[date] = mapped_column(Date)
    description: Mapped[str] = mapped_column(Unicode(500), default="")
    currency: Mapped[str] = mapped_column(String(3), server_default="USD")
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    transaction_type: Mapped[str] = mapped_column(String(10))
    reference_number: Mapped[str] = mapped_column(Unicode(100), default="")
    customer_name: Mapped[str] = mapped_column(Unicode(200), default="")
    import_batch: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default=ReconciliationStatus.UNMATCHED.value)


class ReconciliationRecord(OrgScopedMixin, TimestampMixin, Base):
    """A proposed or decided match for a bank transaction."""

    __tablename__ = "reconciliation_records"
    __table_args__ = (
        CheckConstraint("confidence BETWEEN 0 AND 100", name="confidence"),
        CheckConstraint(sql_in("status", ReconciliationStatus), name="status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    bank_transaction_id: Mapped[int] = mapped_column(ForeignKey("bank_transactions.id"), index=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"))
    expense_id: Mapped[int | None] = mapped_column(ForeignKey("expenses.id"))
    match_type: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20))
    proposed_by_id: Mapped[int | None] = mapped_column(Integer)
    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)

    bank_transaction: Mapped[BankTransaction] = relationship()
    invoice: Mapped[Invoice | None] = relationship()
    payment: Mapped[Payment | None] = relationship()
    expense: Mapped[Expense | None] = relationship()


class ChatSession(OrgScopedMixin, TimestampMixin, Base):
    """A conversation; private to the user who started it."""

    __tablename__ = "chat_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(Unicode(200))

    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="session", cascade="all, delete-orphan", order_by="ChatMessage.id"
    )


class ChatMessage(Base):
    """One chat message; ``payload`` stores tables, charts and the agent trace."""

    __tablename__ = "chat_messages"
    __table_args__ = (CheckConstraint("sender IN ('user', 'assistant')", name="sender"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("chat_sessions.id"), index=True)
    sender: Mapped[str] = mapped_column(String(10))
    content: Mapped[str] = mapped_column(UnicodeText)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session: Mapped[ChatSession] = relationship(back_populates="messages")


class PendingApproval(OrgScopedMixin, TimestampMixin, Base):
    """An action proposed by an AI agent that needs an authorized human decision."""

    __tablename__ = "pending_approvals"
    __table_args__ = (CheckConstraint(sql_in("status", ApprovalStatus), name="status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    action_type: Mapped[str] = mapped_column(String(50))
    summary: Mapped[str] = mapped_column(Unicode(500))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default=ApprovalStatus.PENDING.value)
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Notification(OrgScopedMixin, TimestampMixin, Base):
    """An in-app message for everyone in the organization."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    category: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(Unicode(200))
    message: Mapped[str] = mapped_column(Unicode(1000))
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditLog(OrgScopedMixin, Base):
    """Append-only trail of security and financial events."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_organization_id_created_at", "organization_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    user_email: Mapped[str] = mapped_column(Unicode(254), default="")
    action: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ip_address: Mapped[str] = mapped_column(String(45), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


event.listen(BankTransaction, "before_insert", fill_currency)
