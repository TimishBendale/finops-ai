"""Repositories for customers, invoices, payments and expenses."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, update
from sqlalchemy.orm import joinedload

from backend.app.models import (
    BankTransaction,
    ChatSession,
    Customer,
    Expense,
    Invoice,
    Payment,
    PendingApproval,
    ReconciliationRecord,
    User,
)
from backend.app.models.enums import InvoiceStatus, PaymentStatus
from backend.app.repositories.base import OrgRepository
from backend.app.utils.dates import today, utcnow
from backend.app.utils.money import money

OPEN_STATES = (InvoiceStatus.PENDING.value, InvoiceStatus.PARTIALLY_PAID.value)
BILLED_STATES = (*OPEN_STATES, InvoiceStatus.PAID.value)


def date_between(column: ColumnElement[date], start: date | None, end: date | None) -> list[ColumnElement[bool]]:
    """Inclusive, optionally open-ended date conditions."""
    conditions = []
    if start:
        conditions.append(column >= start)
    if end:
        conditions.append(column <= end)
    return conditions


class CustomerRepository(OrgRepository[Customer]):
    model = Customer
    label = "Customer"
    default_sort = "company_name"
    sortable: ClassVar = {
        "company_name": Customer.company_name,
        "customer_name": Customer.customer_name,
        "created_at": Customer.created_at,
        "credit_limit": Customer.credit_limit,
        "status": Customer.status,
        "city": Customer.city,
    }

    def filters(
        self, search: str | None = None, status: str | None = None, country: str | None = None
    ) -> list[ColumnElement[bool]]:
        """Translate list filters into conditions."""
        conditions: list[ColumnElement[bool]] = []
        if search:
            conditions.append(
                or_(
                    *(
                        column.icontains(search, autoescape=True)
                        for column in (
                            Customer.company_name,
                            Customer.customer_name,
                            Customer.email,
                            Customer.city,
                        )
                    )
                )
            )
        if status:
            conditions.append(Customer.status == status)
        if country:
            conditions.append(Customer.country == country)
        return conditions

    def names(self) -> list[str]:
        """Company names only, without loading the customers."""
        query = select(Customer.company_name).where(Customer.organization_id == self.organization_id)
        return list(self.db.scalars(query))

    def balances(self, customer_ids: list[int] | None = None) -> dict[int, tuple[Decimal, Decimal]]:
        """Map customer id to ``(outstanding, overdue)`` with one query each."""
        due = func.sum(Invoice.base_total - Invoice.base_paid)
        base = (
            select(Invoice.customer_id, due)
            .where(
                Invoice.organization_id == self.organization_id,
                Invoice.payment_state.in_(OPEN_STATES),
            )
            .group_by(Invoice.customer_id)
        )
        if customer_ids is not None:
            base = base.where(Invoice.customer_id.in_(customer_ids))
        outstanding = {cid: money(value) for cid, value in self.db.execute(base)}
        overdue = {cid: money(value) for cid, value in self.db.execute(base.where(Invoice.due_date < today()))}
        return {cid: (value, overdue.get(cid, money(0))) for cid, value in outstanding.items()}

    def has_financial_records(self, customer_id: int) -> bool:
        """Whether any invoice or payment references the customer."""
        return any(
            self.db.scalar(select(func.count()).where(model.customer_id == customer_id)) for model in (Invoice, Payment)
        )


class InvoiceRepository(OrgRepository[Invoice]):
    model = Invoice
    label = "Invoice"
    default_sort = "issue_date"
    sortable: ClassVar = {
        "issue_date": Invoice.issue_date,
        "due_date": Invoice.due_date,
        "invoice_number": Invoice.invoice_number,
        "total_amount": Invoice.total_amount,
        "balance": Invoice.total_amount - Invoice.amount_paid,
        "created_at": Invoice.created_at,
    }

    def query(self) -> Select[tuple[Invoice]]:
        """Invoices with their customer eagerly loaded."""
        return super().query().options(joinedload(Invoice.customer))

    def filters(
        self,
        search: str | None = None,
        status: str | None = None,
        customer_id: int | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> list[ColumnElement[bool]]:
        """Translate list filters; ``status`` matches the status shown to users."""
        conditions = date_between(Invoice.issue_date, start, end)
        if search:
            conditions.append(Invoice.invoice_number.icontains(search, autoescape=True))
        if customer_id:
            conditions.append(Invoice.customer_id == customer_id)
        if status:
            conditions.append(self.status_condition(status))
        return conditions

    @staticmethod
    def status_condition(status: str) -> ColumnElement[bool]:
        """SQL equivalent of ``Invoice.status``."""
        if status == InvoiceStatus.OVERDUE:
            return and_(Invoice.payment_state.in_(OPEN_STATES), Invoice.due_date < today())
        if status in OPEN_STATES:
            return and_(Invoice.payment_state == status, Invoice.due_date >= today())
        return Invoice.payment_state == status

    def lock(self, invoice_id: int) -> Invoice:
        """Lock the row until the transaction ends, then read its fresh state.

        A no-op UPDATE takes an exclusive row lock on SQL Server and the write
        lock on SQLite, so concurrent payments on one invoice are serialised on
        both databases with the same code.
        """
        self.db.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id, Invoice.organization_id == self.organization_id)
            .values(updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        invoice = self.db.scalar(self.query().where(Invoice.id == invoice_id).execution_options(populate_existing=True))
        return invoice if invoice is not None else self.get(invoice_id)

    def open_invoices(self, customer_id: int | None = None) -> list[Invoice]:
        """Invoices awaiting payment, oldest due date first."""
        statement = self.query().where(Invoice.payment_state.in_(OPEN_STATES))
        if customer_id:
            statement = statement.where(Invoice.customer_id == customer_id)
        return list(self.db.scalars(statement.order_by(Invoice.due_date, Invoice.id)))

    def by_number(self, number: str) -> Invoice | None:
        """Find an invoice by its number (case-insensitive)."""
        return self.db.scalar(self.query().where(func.upper(Invoice.invoice_number) == number.upper()))


class PaymentRepository(OrgRepository[Payment]):
    model = Payment
    label = "Payment"
    default_sort = "payment_date"
    sortable: ClassVar = {
        "payment_date": Payment.payment_date,
        "amount": Payment.amount,
        "transaction_reference": Payment.transaction_reference,
        "created_at": Payment.created_at,
    }

    def query(self) -> Select[tuple[Payment]]:
        """Payments with customer and invoice eagerly loaded."""
        return super().query().options(joinedload(Payment.customer), joinedload(Payment.invoice))

    def filters(
        self,
        search: str | None = None,
        method: str | None = None,
        status: str | None = None,
        customer_id: int | None = None,
        invoice_id: int | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> list[ColumnElement[bool]]:
        """Translate list filters into conditions."""
        conditions = date_between(Payment.payment_date, start, end)
        if search:
            invoice_ids = select(Invoice.id).where(
                Invoice.organization_id == self.organization_id,
                Invoice.invoice_number.icontains(search, autoescape=True),
            )
            conditions.append(
                or_(
                    Payment.transaction_reference.icontains(search, autoescape=True),
                    Payment.invoice_id.in_(invoice_ids),
                )
            )
        if method:
            conditions.append(Payment.payment_method == method)
        if status:
            conditions.append(Payment.status == status)
        if customer_id:
            conditions.append(Payment.customer_id == customer_id)
        if invoice_id:
            conditions.append(Payment.invoice_id == invoice_id)
        return conditions

    def completed(self, start: date | None = None, end: date | None = None) -> list[Payment]:
        """Completed payments in a range, oldest first."""
        statement = self.query().where(
            Payment.status == PaymentStatus.COMPLETED.value,
            *date_between(Payment.payment_date, start, end),
        )
        return list(self.db.scalars(statement.order_by(Payment.payment_date, Payment.id)))


class ExpenseRepository(OrgRepository[Expense]):
    model = Expense
    label = "Expense"
    default_sort = "expense_date"
    sortable: ClassVar = {
        "expense_date": Expense.expense_date,
        "amount": Expense.amount,
        "category": Expense.category,
        "vendor": Expense.vendor,
        "created_at": Expense.created_at,
    }

    def filters(
        self,
        search: str | None = None,
        category: str | None = None,
        status: str | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> list[ColumnElement[bool]]:
        """Translate list filters into conditions."""
        conditions = date_between(Expense.expense_date, start, end)
        if search:
            conditions.append(
                or_(
                    *(
                        column.icontains(search, autoescape=True)
                        for column in (Expense.vendor, Expense.description, Expense.reference)
                    )
                )
            )
        if category:
            conditions.append(Expense.category == category)
        if status:
            conditions.append(Expense.status == status)
        return conditions

    def in_range(self, start: date | None = None, end: date | None = None) -> list[Expense]:
        """Expenses in a range, oldest first."""
        statement = self.query().where(*date_between(Expense.expense_date, start, end))
        return list(self.db.scalars(statement.order_by(Expense.expense_date, Expense.id)))


class BankTransactionRepository(OrgRepository[BankTransaction]):
    model = BankTransaction
    label = "Bank transaction"


class ReconciliationRepository(OrgRepository[ReconciliationRecord]):
    model = ReconciliationRecord
    label = "Reconciliation record"
    default_sort = "id"
    sortable: ClassVar = {
        "confidence": ReconciliationRecord.confidence,
        "created_at": ReconciliationRecord.created_at,
    }

    def query(self) -> Select[tuple[ReconciliationRecord]]:
        """Records with everything needed to display them."""
        return (
            super()
            .query()
            .options(
                joinedload(ReconciliationRecord.bank_transaction),
                joinedload(ReconciliationRecord.invoice).joinedload(Invoice.customer),
                joinedload(ReconciliationRecord.payment),
                joinedload(ReconciliationRecord.expense),
            )
        )


class ApprovalRepository(OrgRepository[PendingApproval]):
    model = PendingApproval
    label = "Approval request"


class UserRepository(OrgRepository[User]):
    model = User
    label = "User"


class ChatRepository(OrgRepository[ChatSession]):
    model = ChatSession
    label = "Conversation"
