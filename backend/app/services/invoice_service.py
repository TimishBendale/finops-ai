"""Invoice lifecycle."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.app.core.errors import BusinessRuleError, ConflictError
from backend.app.core.permissions import Permission
from backend.app.models import Invoice, InvoiceItem, InvoiceSequence, ReconciliationRecord
from backend.app.models.enums import CustomerStatus, InvoiceStatus
from backend.app.repositories import CustomerRepository, InvoiceRepository
from backend.app.schemas.finance import InvoiceIn
from backend.app.services.context import RequestContext
from backend.app.services.idempotency import fingerprint, first_result
from backend.app.utils.dates import today
from backend.app.utils.money import calculate_invoice_totals


class InvoiceService:
    """Create, edit, cancel and query invoices."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.repo = InvoiceRepository(ctx.db, ctx.org_id)
        self.customers = CustomerRepository(ctx.db, ctx.org_id)

    # -- queries -----------------------------------------------------------
    def list(self, *, search=None, status=None, customer_id=None, start=None, end=None, **paging):
        """Filtered page of invoices as ``(rows, total)``."""
        self.ctx.require(Permission.INVOICE_READ)
        conditions = self.repo.filters(search, status, customer_id, start, end)
        return self.repo.search(conditions, **paging)

    def get(self, invoice_id: int) -> Invoice:
        """One invoice."""
        self.ctx.require(Permission.INVOICE_READ)
        return self.repo.get(invoice_id)

    # -- commands ----------------------------------------------------------
    def _next_number(self, year: int) -> str:
        """Reserve the next number inside the current transaction.

        ``UPDATE ... SET n = n + 1`` holds a row lock until commit, so two
        concurrent creations can never receive the same number.
        """
        db, org_id = self.ctx.db, self.ctx.org_id
        key = (InvoiceSequence.organization_id == org_id, InvoiceSequence.sequence_year == year)
        bump = (
            update(InvoiceSequence)
            .where(*key)
            .values(last_number=InvoiceSequence.last_number + 1)
            .execution_options(synchronize_session=False)
        )
        if db.execute(bump).rowcount == 0:
            try:
                with db.begin_nested():
                    db.add(InvoiceSequence(organization_id=org_id, sequence_year=year, last_number=1))
            except IntegrityError:  # another request created this year's row first
                db.execute(bump)
        number = db.scalar(select(InvoiceSequence.last_number).where(*key))
        return f"INV-{year}-{number:04d}"

    def _apply(self, invoice: Invoice, data: InvoiceIn) -> None:
        try:
            totals = calculate_invoice_totals(
                [(item.quantity, item.unit_price) for item in data.items],
                data.discount,
                data.tax_rate,
            )
        except ValueError as exc:
            raise BusinessRuleError(str(exc)) from exc
        # An edit that does not mention the currency keeps the invoice's own.
        currency = data.currency or invoice.currency
        rate = data.exchange_rate
        if rate is None and currency == invoice.currency:
            rate = invoice.exchange_rate
        invoice.currency, invoice.exchange_rate = self.ctx.exchange(currency, rate)
        invoice.customer_id = data.customer_id
        invoice.issue_date = data.issue_date
        invoice.due_date = data.due_date
        invoice.subtotal = totals.subtotal
        invoice.discount = totals.discount
        invoice.tax_rate = data.tax_rate
        invoice.tax_amount = totals.tax_amount
        invoice.total_amount = totals.total
        invoice.notes = data.notes
        invoice.items = [
            InvoiceItem(
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=line_total,
            )
            for item, line_total in zip(data.items, totals.line_totals, strict=True)
        ]

    def _check_customer(self, customer_id: int) -> None:
        customer = self.customers.get(customer_id)
        if customer.status != CustomerStatus.ACTIVE:
            raise BusinessRuleError("Invoices can only be created for active customers.")

    @staticmethod
    def _issued_state(invoice: Invoice) -> str:
        """A zero-total invoice has nothing to collect and is Paid immediately."""
        return (InvoiceStatus.PENDING if invoice.total_amount > 0 else InvoiceStatus.PAID).value

    def create(self, data: InvoiceIn, idempotency_key: str | None = None) -> Invoice:
        """Create a draft or issued invoice with a unique number; retries with the same key are harmless."""
        self.ctx.require(Permission.INVOICE_WRITE)
        digest = fingerprint(data) if idempotency_key else None
        if existing := first_result(self.repo, idempotency_key, digest):
            return existing
        self._check_customer(data.customer_id)
        try:
            with self.ctx.transaction():
                invoice = Invoice(
                    created_by_id=self.ctx.user.id,
                    amount_paid=0,
                    idempotency_key=idempotency_key,
                    request_hash=digest,
                )
                self._apply(invoice, data)
                invoice.payment_state = InvoiceStatus.DRAFT.value if data.is_draft else self._issued_state(invoice)
                invoice.invoice_number = self._next_number(data.issue_date.year)
                self.repo.add(invoice)
                self.ctx.audit(
                    "invoice.created",
                    "invoice",
                    invoice.id,
                    number=invoice.invoice_number,
                    total=invoice.total_amount,
                )
        except IntegrityError:
            # Two copies of one request arrived together; the other one won.
            if existing := first_result(self.repo, idempotency_key, digest):
                return existing
            raise
        return self.repo.get(invoice.id)

    def update(self, invoice_id: int, data: InvoiceIn) -> Invoice:
        """Edit a draft or an issued invoice that has no payments yet."""
        self.ctx.require(Permission.INVOICE_WRITE)
        with self.ctx.transaction():
            invoice = self.repo.lock(invoice_id)
            if invoice.payment_state not in (InvoiceStatus.DRAFT, InvoiceStatus.PENDING):
                raise ConflictError(f"A {invoice.payment_state.lower()} invoice cannot be edited.")
            if data.is_draft and invoice.payment_state != InvoiceStatus.DRAFT:
                raise ConflictError("An issued invoice cannot be turned back into a draft.")
            if data.customer_id != invoice.customer_id:
                self._check_customer(data.customer_id)
            before = invoice.total_amount
            self._apply(invoice, data)
            if not data.is_draft:
                invoice.payment_state = self._issued_state(invoice)
            self.ctx.audit(
                "invoice.updated",
                "invoice",
                invoice.id,
                number=invoice.invoice_number,
                old_total=before,
                new_total=invoice.total_amount,
            )
        self.ctx.db.expire(invoice)
        return self.repo.get(invoice_id)

    def issue(self, invoice_id: int) -> Invoice:
        """Turn a draft into a pending invoice."""
        self.ctx.require(Permission.INVOICE_WRITE)
        with self.ctx.transaction():
            invoice = self.repo.lock(invoice_id)
            if invoice.payment_state != InvoiceStatus.DRAFT:
                raise ConflictError("Only draft invoices can be issued.")
            invoice.payment_state = self._issued_state(invoice)
            self.ctx.audit("invoice.issued", "invoice", invoice.id, number=invoice.invoice_number)
        return invoice

    def cancel(self, invoice_id: int) -> Invoice:
        """Cancel an invoice that has received no money."""
        self.ctx.require(Permission.INVOICE_WRITE)
        with self.ctx.transaction():
            invoice = self.repo.lock(invoice_id)
            if invoice.payment_state not in (InvoiceStatus.DRAFT, InvoiceStatus.PENDING):
                raise ConflictError(f"A {invoice.payment_state.lower()} invoice cannot be cancelled.")
            invoice.payment_state = InvoiceStatus.CANCELLED.value
            self.ctx.audit("invoice.cancelled", "invoice", invoice.id, number=invoice.invoice_number)
        return invoice

    def delete(self, invoice_id: int) -> None:
        """Delete a draft. Anything already issued must be cancelled instead."""
        self.ctx.require(Permission.INVOICE_WRITE)
        with self.ctx.transaction() as db:
            invoice = self.repo.lock(invoice_id)
            if invoice.payment_state != InvoiceStatus.DRAFT:
                raise ConflictError("Only draft invoices can be deleted. Cancel this invoice instead.")
            if db.scalar(select(ReconciliationRecord.id).where(ReconciliationRecord.invoice_id == invoice.id).limit(1)):
                raise ConflictError("This invoice is referenced by a reconciliation record.")
            self.ctx.audit("invoice.deleted", "invoice", invoice.id, number=invoice.invoice_number)
            db.delete(invoice)

    # -- receivables -------------------------------------------------------
    def overdue(self, min_days: int = 1, customer_id: int | None = None) -> list[Invoice]:
        """Open invoices at least ``min_days`` late, most overdue first."""
        self.ctx.require(Permission.INVOICE_READ)
        return [i for i in self.repo.open_invoices(customer_id) if i.days_overdue >= max(min_days, 1)]


def aging_bucket(due: date, as_of: date | None = None) -> str:
    """Aging category for a due date."""
    late = ((as_of or today()) - due).days
    for limit, name in ((0, "Current"), (30, "1-30 days"), (60, "31-60 days"), (90, "61-90 days")):
        if late <= limit:
            return name
    return "Over 90 days"


AGING_BUCKETS = ("Current", "1-30 days", "31-60 days", "61-90 days", "Over 90 days")
