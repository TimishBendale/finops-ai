"""Payment processing."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.app.core.errors import BusinessRuleError, ConflictError
from backend.app.core.permissions import Permission
from backend.app.models import BankTransaction, Invoice, Payment, ReconciliationRecord
from backend.app.models.enums import InvoiceStatus, PaymentStatus, ReconciliationStatus
from backend.app.repositories import InvoiceRepository, PaymentRepository
from backend.app.schemas.finance import PaymentIn
from backend.app.services.context import RequestContext
from backend.app.utils.dates import today, utcnow
from backend.app.utils.money import to_base

# A reconciliation record in one of these states claims its payment.
LINKED_STATES = (
    ReconciliationStatus.MATCHED.value,
    ReconciliationStatus.SUGGESTED.value,
    ReconciliationStatus.NEEDS_REVIEW.value,
)


def refresh_payment_state(invoice: Invoice) -> None:
    """Derive the stored state from the amounts."""
    if invoice.amount_paid <= 0:
        invoice.payment_state = InvoiceStatus.PENDING.value
    elif invoice.amount_paid < invoice.total_amount:
        invoice.payment_state = InvoiceStatus.PARTIALLY_PAID.value
    else:
        invoice.payment_state = InvoiceStatus.PAID.value


class PaymentService:
    """Record, void and query payments."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.repo = PaymentRepository(ctx.db, ctx.org_id)
        self.invoices = InvoiceRepository(ctx.db, ctx.org_id)

    def list(
        self,
        *,
        search=None,
        method=None,
        status=None,
        customer_id=None,
        invoice_id=None,
        start=None,
        end=None,
        **paging,
    ):
        """Filtered page of payments as ``(rows, total)``."""
        self.ctx.require(Permission.PAYMENT_READ)
        conditions = self.repo.filters(search, method, status, customer_id, invoice_id, start, end)
        return self.repo.search(conditions, **paging)

    def get(self, payment_id: int) -> Payment:
        """One payment."""
        self.ctx.require(Permission.PAYMENT_READ)
        return self.repo.get(payment_id)

    def _replay(self, key: str, data: PaymentIn) -> Payment | None:
        """Return the original payment for a retried request."""
        existing = self.ctx.db.scalar(self.repo.query().where(Payment.idempotency_key == key))
        if existing and (existing.invoice_id, existing.amount) != (data.invoice_id, data.amount):
            raise ConflictError("This idempotency key was already used for a different payment.")
        if existing and existing.status == PaymentStatus.VOIDED:
            raise ConflictError("This payment was already recorded and then voided. Start a new payment.")
        return existing

    def record(self, data: PaymentIn, idempotency_key: str | None = None) -> Payment:
        """Record a payment atomically; retries with the same key are harmless."""
        self.ctx.require(Permission.PAYMENT_WRITE)
        try:
            with self.ctx.transaction():
                payment = self.apply(data, idempotency_key)
        except IntegrityError as exc:
            if idempotency_key and (existing := self._replay(idempotency_key, data)):
                return existing
            raise ConflictError("This transaction reference has already been recorded.") from exc
        return self.repo.get(payment.id)

    def apply(self, data: PaymentIn, idempotency_key: str | None = None) -> Payment:
        """Payment logic without commit, so reconciliation can compose it.

        Caller must hold a transaction. The invoice row is locked first, so the
        balance check and the update cannot interleave with another payment.
        """
        self.ctx.require(Permission.PAYMENT_WRITE)
        invoice = self.invoices.lock(data.invoice_id)
        if idempotency_key and (existing := self._replay(idempotency_key, data)):
            return existing
        if invoice.payment_state in (InvoiceStatus.CANCELLED, InvoiceStatus.DRAFT):
            raise ConflictError(f"Payments cannot be recorded against a {invoice.payment_state.lower()} invoice.")
        if invoice.payment_state == InvoiceStatus.PAID:
            raise ConflictError("This invoice is already fully paid.")
        if data.payment_date > today():
            raise BusinessRuleError("The payment date cannot be in the future.")
        if data.payment_date < invoice.issue_date:
            raise BusinessRuleError(
                f"The payment date cannot be earlier than the invoice date ({invoice.issue_date:%d %b %Y})."
            )
        if data.amount > invoice.balance:
            owed = self.ctx.format_money(invoice.balance, invoice.currency)
            raise BusinessRuleError(f"The payment exceeds the remaining balance of {owed}.")
        rate = data.exchange_rate
        if rate is None and invoice.currency == self.ctx.base_currency:
            rate = Decimal("1")
        _, rate = self.ctx.exchange(invoice.currency, rate)
        # What this part of the invoice is worth at the invoice's rate, against the cash received.
        paid = invoice.amount_paid
        booked = to_base(paid + data.amount, invoice.exchange_rate) - to_base(paid, invoice.exchange_rate)
        difference = to_base(data.amount, rate) - booked
        reference = data.transaction_reference or f"PAY-{uuid.uuid4().hex[:12].upper()}"
        if self._reference_exists(reference):
            raise ConflictError(f"Transaction reference '{reference}' has already been recorded.")
        payment = self.repo.add(
            Payment(
                invoice_id=invoice.id,
                customer_id=invoice.customer_id,
                payment_date=data.payment_date,
                amount=data.amount,
                currency=invoice.currency,
                exchange_rate=rate,
                exchange_difference=difference,
                payment_method=data.payment_method.value,
                transaction_reference=reference,
                idempotency_key=idempotency_key,
                notes=data.notes,
                created_by_id=self.ctx.user.id,
            )
        )
        invoice.amount_paid = invoice.amount_paid + data.amount
        refresh_payment_state(invoice)
        self.ctx.audit(
            "payment.recorded",
            "payment",
            payment.id,
            invoice=invoice.invoice_number,
            amount=data.amount,
            currency=invoice.currency,
            exchange_rate=rate,
            reference=reference,
        )
        self.ctx.notify(
            "payment",
            "Payment received",
            f"{self.ctx.format_money(data.amount, invoice.currency)} received for {invoice.invoice_number}.",
        )
        return payment

    def _reference_exists(self, reference: str) -> bool:
        return (
            self.ctx.db.scalar(
                select(Payment.id).where(
                    Payment.organization_id == self.ctx.org_id,
                    Payment.transaction_reference == reference,
                )
            )
            is not None
        )

    def _release_bank_matches(self, payment: Payment) -> None:
        """Bank transactions matched to a voided payment need a new match."""
        db = self.ctx.db
        mine = (
            ReconciliationRecord.organization_id == self.ctx.org_id,
            ReconciliationRecord.payment_id == payment.id,
            ReconciliationRecord.status.in_(LINKED_STATES),
        )
        ids = db.scalars(select(ReconciliationRecord.bank_transaction_id).where(*mine)).all()
        for transaction_id in sorted(set(ids)):
            db.execute(
                update(BankTransaction)
                .where(BankTransaction.id == transaction_id, BankTransaction.organization_id == self.ctx.org_id)
                .values(status=ReconciliationStatus.UNMATCHED.value, updated_at=utcnow())
            )
        for record in db.scalars(select(ReconciliationRecord).where(*mine).execution_options(populate_existing=True)):
            record.status = ReconciliationStatus.REJECTED.value
            record.reviewed_by_id, record.reviewed_at = self.ctx.user.id, utcnow()
            record.reasons = [*record.reasons, f"Payment {payment.transaction_reference} was voided"]
            self.ctx.audit("reconciliation.released", "reconciliation", record.id, payment=payment.id)

    def void(self, payment_id: int, reason: str) -> Payment:
        """Reverse a payment while keeping it in the history."""
        self.ctx.require(Permission.PAYMENT_VOID)
        with self.ctx.transaction() as db:
            # Bank rows first: approvals lock in the same order, so the two cannot deadlock.
            self._release_bank_matches(self.repo.get(payment_id))
            invoice = self.invoices.lock(self.repo.get(payment_id).invoice_id)
            payment = db.scalar(
                self.repo.query().where(Payment.id == payment_id).execution_options(populate_existing=True)
            )
            if payment.status == PaymentStatus.VOIDED:
                raise ConflictError("This payment has already been voided.")
            payment.status = PaymentStatus.VOIDED.value
            payment.notes = f"{payment.notes} [Voided: {reason}]".strip()[:1000]
            invoice.amount_paid = max(invoice.amount_paid - payment.amount, Decimal("0"))
            refresh_payment_state(invoice)
            self.ctx.audit(
                "payment.voided",
                "payment",
                payment.id,
                invoice=invoice.invoice_number,
                amount=payment.amount,
                reason=reason,
            )
        return payment

    def total_received(self, start: date, end: date) -> Decimal:
        """Sum of completed payments in a range."""
        self.ctx.require(Permission.PAYMENT_READ)
        return sum((p.base_amount for p in self.repo.completed(start, end)), Decimal("0.00"))
