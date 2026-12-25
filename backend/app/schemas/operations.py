"""Reconciliation, AI, notification and audit schemas."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.schemas.common import ExchangeRate, OrmModel, RecordId, Text


class BankTransactionOut(OrmModel):
    id: int
    external_id: str
    transaction_date: date
    description: str
    amount: Decimal
    currency: str
    transaction_type: str
    reference_number: str
    customer_name: str
    import_batch: str
    status: str


class ImportRowError(BaseModel):
    row: int
    message: str


class ImportResult(BaseModel):
    """Outcome of a CSV upload; with ``preview`` nothing was stored."""

    preview: bool
    batch: str
    total_rows: int
    valid_rows: int
    imported: int
    duplicates: int
    errors: list[ImportRowError]
    rows: list[dict[str, Any]]


class ReconciliationOut(OrmModel):
    id: int
    bank_transaction: BankTransactionOut
    invoice_id: int | None
    invoice_number: str | None = None
    invoice_customer: str | None = None
    invoice_balance: Decimal | None = None
    invoice_currency: str | None = None
    payment_id: int | None
    expense_id: int | None
    match_type: str
    confidence: Decimal
    reasons: list[str]
    status: str
    proposed_action: str = ""
    reviewed_by_id: int | None
    reviewed_at: datetime | None
    created_at: datetime


class AnalyzeResult(BaseModel):
    analyzed: int
    suggested: int
    needs_review: int
    duplicates: int
    unmatched: int
    records: list[ReconciliationOut]


class RecordIds(BaseModel):
    record_ids: list[RecordId] = Field(min_length=1, max_length=200)
    # Needed only to approve payments on invoices in a foreign currency.
    exchange_rate: ExchangeRate | None = None


class DecisionFailure(BaseModel):
    record_id: int
    message: str


class DecisionResult(BaseModel):
    succeeded: list[int]
    failed: list[DecisionFailure]


class ManualMatch(BaseModel):
    bank_transaction_id: RecordId
    invoice_id: RecordId


class ChatRequest(BaseModel):
    message: Text(2000, 1)
    session_id: RecordId | None = None


class ChatResponse(BaseModel):
    session_id: int
    answer: str
    mode: Literal["demo", "llm"]
    provider: str | None
    intents: list[str]
    agents: list[str]
    trace: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    tables: list[dict[str, Any]]
    charts: list[dict[str, Any]]
    downloads: list[dict[str, Any]]
    pending_approvals: list[dict[str, Any]]
    warnings: list[str]


class ChatMessageOut(OrmModel):
    id: int
    sender: str
    content: str
    payload: dict[str, Any]
    created_at: datetime


class ChatSessionOut(OrmModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime


class ChatHistory(BaseModel):
    sessions: list[ChatSessionOut]
    session_id: int | None
    messages: list[ChatMessageOut]


class ForecastRequest(BaseModel):
    horizon_days: int = Field(default=30, ge=1, le=90)


Change = Annotated[Decimal, Field(max_digits=15, decimal_places=2)]


class ScenarioRequest(BaseModel):
    """Assumptions to change in a what-if simulation."""

    model_config = ConfigDict(extra="forbid")

    horizon_days: int = Field(default=90, ge=7, le=90)
    expense_change_pct: Annotated[Change, Field(ge=-100, le=500)] = Decimal(0)
    revenue_change_pct: Annotated[Change, Field(ge=-100, le=500)] = Decimal(0)
    monthly_expense_change: Annotated[Change, Field(ge=-1_000_000_000, le=1_000_000_000)] = Decimal(0)
    payment_delay_days: int = Field(default=0, ge=0, le=180)
    collect_overdue: bool = False

    def has_changes(self) -> bool:
        """Whether anything differs from the current situation."""
        return any(self.model_dump(exclude={"horizon_days"}).values())


class TieOutCurrency(BaseModel):
    """Unexplained money in one currency."""

    currency: str
    bank_count: int
    bank_in: Decimal
    bank_out: Decimal
    books_count: int
    books_in: Decimal
    books_out: Decimal
    difference: Decimal  # what the bank shows beyond the books


class TieOut(BaseModel):
    """Bank lines without a record, and records not seen at the bank."""

    start_date: date | None  # None while no statement has been imported
    end_date: date | None
    currencies: list[TieOutCurrency]
    bank_only: list[dict[str, Any]]
    books_only: list[dict[str, Any]]


class ApprovalOut(BaseModel):
    """A proposed action with the reasons for it and what it would change."""

    id: int
    action_type: str
    summary: str
    payload: dict[str, Any]
    status: str  # Pending, Approved, Rejected or Expired
    requested_by: str
    decided_by: str | None
    decided_at: datetime | None
    evidence: list[ReconciliationOut]
    impact: dict[str, Any] | None
    result: dict[str, Any] | None
    reason: str = ""  # why it was declined, if the administrator said
    blocked: str | None = None  # why the current user cannot approve it
    expires_at: datetime
    created_at: datetime


class ApprovalDecision(BaseModel):
    approve: bool
    reason: Text(300) = ""


class NotificationOut(OrmModel):
    id: int
    category: str
    title: str
    message: str
    is_read: bool
    created_at: datetime


class AuditLogOut(OrmModel):
    id: int
    user_email: str
    action: str
    entity_type: str
    entity_id: int | None
    details: dict[str, Any]
    ip_address: str
    created_at: datetime
