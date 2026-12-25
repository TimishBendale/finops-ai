"""Customers, invoices, payments and expenses."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Unicode,
    UniqueConstraint,
    event,
    select,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database.base import Base, OrgScopedMixin, TimestampMixin
from backend.app.models.enums import (
    CustomerStatus,
    ExpenseCategory,
    ExpenseStatus,
    InvoiceStatus,
    PaymentMethod,
    PaymentStatus,
    sql_in,
)
from backend.app.models.identity import OrganizationSettings
from backend.app.utils.dates import today
from backend.app.utils.money import to_base


class CurrencyMixin:
    """Currency of a record's amounts and its rate into the organization's base currency."""

    currency: Mapped[str] = mapped_column(String(3), server_default="USD")
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(18, 6), default=Decimal("1"), server_default="1")


def _once_only(table: str) -> Index:
    """At most one record per organization for each repeat-safe request key.

    SQL Server treats NULLs as equal in unique indexes, hence the filter.
    """
    return Index(
        f"uq_{table}_organization_id_idempotency_key",
        "organization_id",
        "idempotency_key",
        unique=True,
        mssql_where=text("idempotency_key IS NOT NULL"),
        sqlite_where=text("idempotency_key IS NOT NULL"),
    )


class RepeatSafeMixin:
    """The key of the request that created a record, and a fingerprint of what it asked for."""

    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    request_hash: Mapped[str | None] = mapped_column(String(64))


class Customer(OrgScopedMixin, TimestampMixin, Base):
    """A customer that can be invoiced."""

    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("organization_id", "email"),
        CheckConstraint(sql_in("status", CustomerStatus), name="status"),
        CheckConstraint("credit_limit >= 0", name="credit_limit"),
        CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="terms"),
        Index("ix_customers_organization_id_company_name", "organization_id", "company_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_name: Mapped[str] = mapped_column(Unicode(150))
    company_name: Mapped[str] = mapped_column(Unicode(200))
    email: Mapped[str] = mapped_column(Unicode(254))
    phone: Mapped[str] = mapped_column(Unicode(40), default="")
    billing_address: Mapped[str] = mapped_column(Unicode(400), default="")
    city: Mapped[str] = mapped_column(Unicode(100), default="")
    state: Mapped[str] = mapped_column(Unicode(100), default="")
    country: Mapped[str] = mapped_column(Unicode(100), default="")
    postal_code: Mapped[str] = mapped_column(Unicode(20), default="")
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30)
    credit_limit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(20), default=CustomerStatus.ACTIVE.value)


class InvoiceSequence(Base):
    """Per-organization, per-year counter behind ``INV-YYYY-NNNN`` numbers."""

    __tablename__ = "invoice_sequences"

    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    sequence_year: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_number: Mapped[int] = mapped_column(Integer, default=0)


class Invoice(OrgScopedMixin, TimestampMixin, CurrencyMixin, RepeatSafeMixin, Base):
    """An invoice header. ``payment_state`` is stored; "Overdue" is derived."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("organization_id", "invoice_number"),
        CheckConstraint(
            sql_in("payment_state", InvoiceStatus, exclude=(InvoiceStatus.OVERDUE,)),
            name="payment_state",
        ),
        CheckConstraint("due_date >= issue_date", name="due_after_issue"),
        CheckConstraint(
            "subtotal >= 0 AND discount >= 0 AND tax_amount >= 0 AND total_amount >= 0",
            name="non_negative",
        ),
        CheckConstraint("amount_paid >= 0 AND amount_paid <= total_amount", name="paid_range"),
        CheckConstraint("tax_rate BETWEEN 0 AND 100", name="tax_rate"),
        _once_only("invoices"),
        Index("ix_invoices_organization_id_issue_date", "organization_id", "issue_date"),
        Index(
            "ix_invoices_organization_id_payment_state_due_date",
            "organization_id",
            "payment_state",
            "due_date",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_number: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    issue_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    discount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    amount_paid: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    payment_state: Mapped[str] = mapped_column(String(20), default=InvoiceStatus.PENDING.value)
    # Derived on every save from the amounts and the invoice's rate; used by all totals.
    base_total: Mapped[Decimal] = mapped_column(Numeric(18, 2), server_default="0")
    base_paid: Mapped[Decimal] = mapped_column(Numeric(18, 2), server_default="0")
    notes: Mapped[str] = mapped_column(Unicode(1000), default="")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    customer: Mapped[Customer] = relationship()
    items: Mapped[list[InvoiceItem]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceItem.id"
    )
    payments: Mapped[list[Payment]] = relationship(back_populates="invoice", order_by="Payment.payment_date")

    @property
    def balance(self) -> Decimal:
        """Amount still owed; nothing is owed on drafts and cancelled invoices."""
        if self.payment_state in (InvoiceStatus.CANCELLED, InvoiceStatus.DRAFT):
            return Decimal("0.00")
        return self.total_amount - self.amount_paid

    @property
    def base_balance(self) -> Decimal:
        """``balance`` in the base currency, at the invoice's rate."""
        if self.payment_state in (InvoiceStatus.CANCELLED, InvoiceStatus.DRAFT):
            return Decimal("0.00")
        return self.base_total - self.base_paid

    @property
    def is_open(self) -> bool:
        """Whether the invoice awaits payment."""
        return self.payment_state in (InvoiceStatus.PENDING, InvoiceStatus.PARTIALLY_PAID)

    @property
    def days_overdue(self) -> int:
        """Days past the due date, or 0 when not overdue."""
        return max((today() - self.due_date).days, 0) if self.is_open else 0

    @property
    def status(self) -> str:
        """Status shown to users, including the dynamic ``Overdue``."""
        return InvoiceStatus.OVERDUE.value if self.days_overdue > 0 else self.payment_state

    @property
    def customer_name(self) -> str:
        """Company name of the billed customer."""
        return self.customer.company_name


class InvoiceItem(Base):
    """One billed line."""

    __tablename__ = "invoice_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint("unit_price >= 0", name="unit_price"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    description: Mapped[str] = mapped_column(Unicode(300))
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    line_total: Mapped[Decimal] = mapped_column(Numeric(18, 2))

    invoice: Mapped[Invoice] = relationship(back_populates="items")


class Payment(OrgScopedMixin, TimestampMixin, CurrencyMixin, Base):
    """Money received against an invoice. Payments are voided, never deleted."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("organization_id", "transaction_reference"),
        _once_only("payments"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint(sql_in("payment_method", PaymentMethod), name="method"),
        CheckConstraint(sql_in("status", PaymentStatus), name="status"),
        Index("ix_payments_organization_id_payment_date", "organization_id", "payment_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    payment_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    payment_method: Mapped[str] = mapped_column(String(30))
    transaction_reference: Mapped[str] = mapped_column(Unicode(100))
    # Cash received in the base currency, and its gain (+) or loss (-) against the invoice's rate.
    base_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), server_default="0")
    exchange_difference: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"), server_default="0")
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default=PaymentStatus.COMPLETED.value)
    notes: Mapped[str] = mapped_column(Unicode(1000), default="")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    invoice: Mapped[Invoice] = relationship(back_populates="payments")
    customer: Mapped[Customer] = relationship()

    @property
    def customer_name(self) -> str:
        """Company name of the paying customer."""
        return self.customer.company_name

    @property
    def invoice_number(self) -> str:
        """Number of the paid invoice."""
        return self.invoice.invoice_number


class Expense(OrgScopedMixin, TimestampMixin, CurrencyMixin, RepeatSafeMixin, Base):
    """Money spent by the organization."""

    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint(sql_in("category", ExpenseCategory), name="category"),
        CheckConstraint(sql_in("payment_method", PaymentMethod), name="method"),
        CheckConstraint(sql_in("status", ExpenseStatus), name="status"),
        Index("ix_expenses_organization_id_expense_date", "organization_id", "expense_date"),
        _once_only("expenses"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    expense_date: Mapped[date] = mapped_column(Date)
    category: Mapped[str] = mapped_column(String(40))
    vendor: Mapped[str] = mapped_column(Unicode(200))
    description: Mapped[str] = mapped_column(Unicode(500), default="")
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    base_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), server_default="0")
    payment_method: Mapped[str] = mapped_column(String(30))
    reference: Mapped[str] = mapped_column(Unicode(100), default="")
    status: Mapped[str] = mapped_column(String(20), default=ExpenseStatus.PENDING.value)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


def fill_currency(_mapper, connection, record) -> None:
    """Records created without a currency are in the organization's base currency."""
    if not record.currency:
        query = select(OrganizationSettings.currency_code).where(
            OrganizationSettings.organization_id == record.organization_id
        )
        record.currency = connection.scalar(query) or "USD"
    if getattr(record, "exchange_rate", 0) is None:
        record.exchange_rate = Decimal("1")


def _price_invoice(mapper, connection, invoice: Invoice) -> None:
    fill_currency(mapper, connection, invoice)
    invoice.base_total = to_base(invoice.total_amount, invoice.exchange_rate)
    invoice.base_paid = to_base(invoice.amount_paid or 0, invoice.exchange_rate)


def _price_amount(mapper, connection, record: Payment | Expense) -> None:
    fill_currency(mapper, connection, record)
    record.base_amount = to_base(record.amount, record.exchange_rate)


for _hook in ("before_insert", "before_update"):
    event.listen(Invoice, _hook, _price_invoice)
    event.listen(Payment, _hook, _price_amount)
    event.listen(Expense, _hook, _price_amount)
