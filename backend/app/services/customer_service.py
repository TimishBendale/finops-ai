"""Customer management."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.core.errors import ConflictError
from backend.app.core.permissions import Permission
from backend.app.models import Customer, Invoice
from backend.app.models.enums import CustomerStatus, PaymentStatus
from backend.app.repositories import CustomerRepository, InvoiceRepository, PaymentRepository
from backend.app.repositories.finance import BILLED_STATES
from backend.app.schemas.finance import (
    CustomerDetail,
    CustomerIn,
    CustomerOut,
    InvoiceOut,
    PaymentOut,
)
from backend.app.services.context import RequestContext
from backend.app.utils.money import ZERO, money


class CustomerService:
    """Create, read, update and retire customers."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.repo = CustomerRepository(ctx.db, ctx.org_id)

    def list(self, *, search=None, status=None, country=None, **paging) -> tuple[list[CustomerOut], int]:
        """Customers with their live balances."""
        self.ctx.require(Permission.CUSTOMER_READ)
        rows, total = self.repo.search(self.repo.filters(search, status, country), **paging)
        # SQL Server caps parameters at 2100, so only filter by id for real pages.
        ids = [row.id for row in rows] if len(rows) <= 500 else None
        balances = self.repo.balances(ids)
        return [self._out(row, balances) for row in rows], total

    @staticmethod
    def _out(customer: Customer, balances: dict) -> CustomerOut:
        out = CustomerOut.model_validate(customer)
        out.outstanding_balance, out.overdue_balance = balances.get(customer.id, (ZERO, ZERO))
        return out

    def get(self, customer_id: int) -> CustomerOut:
        """One customer with balances."""
        self.ctx.require(Permission.CUSTOMER_READ)
        customer = self.repo.get(customer_id)
        return self._out(customer, self.repo.balances([customer_id]))

    def detail(self, customer_id: int) -> CustomerDetail:
        """Customer with recent invoices, payments and lifetime totals."""
        base = self.get(customer_id)
        invoices = InvoiceRepository(self.ctx.db, self.ctx.org_id)
        payments = PaymentRepository(self.ctx.db, self.ctx.org_id)
        invoice_rows, _ = invoices.search(invoices.filters(customer_id=customer_id), page_size=200)
        payment_rows, _ = payments.search(payments.filters(customer_id=customer_id), page_size=200)
        invoiced, paid = self.ctx.db.execute(
            select(func.sum(Invoice.base_total), func.sum(Invoice.base_paid)).where(
                Invoice.organization_id == self.ctx.org_id,
                Invoice.customer_id == customer_id,
                Invoice.payment_state.in_(BILLED_STATES),
            )
        ).one()
        return CustomerDetail(
            **base.model_dump(),
            total_invoiced=money(invoiced),
            total_paid=money(paid),
            invoices=[InvoiceOut.model_validate(row) for row in invoice_rows],
            payments=[PaymentOut.model_validate(row) for row in payment_rows if row.status == PaymentStatus.COMPLETED],
        )

    def _save(self, customer: Customer, action: str) -> CustomerOut:
        try:
            with self.ctx.transaction() as db:
                if customer.id is None:
                    self.repo.add(customer)
                db.flush()
                self.ctx.audit(action, "customer", customer.id, company=customer.company_name)
        except IntegrityError as exc:
            raise ConflictError("A customer with this email already exists.") from exc
        return self.get(customer.id)

    def create(self, data: CustomerIn) -> CustomerOut:
        """Add a customer."""
        self.ctx.require(Permission.CUSTOMER_WRITE)
        values = data.model_dump(mode="python") | {
            "email": data.email.lower(),
            "status": data.status.value,
        }
        return self._save(Customer(**values), "customer.created")

    def update(self, customer_id: int, data: CustomerIn) -> CustomerOut:
        """Replace a customer's details."""
        self.ctx.require(Permission.CUSTOMER_WRITE)
        customer = self.repo.get(customer_id)
        for key, value in data.model_dump().items():
            setattr(customer, key, value)
        customer.email = data.email.lower()
        customer.status = data.status.value
        return self._save(customer, "customer.updated")

    def set_status(self, customer_id: int, status: CustomerStatus) -> CustomerOut:
        """Activate or deactivate without touching financial history."""
        self.ctx.require(Permission.CUSTOMER_WRITE)
        customer = self.repo.get(customer_id)
        customer.status = status.value
        return self._save(customer, f"customer.{status.value.lower()}")

    def delete(self, customer_id: int) -> None:
        """Delete a customer that has no invoices or payments."""
        self.ctx.require(Permission.CUSTOMER_WRITE)
        customer = self.repo.get(customer_id)
        if self.repo.has_financial_records(customer_id):
            raise ConflictError("This customer has invoices or payments and cannot be deleted. Deactivate it instead.")
        with self.ctx.transaction() as db:
            self.ctx.audit("customer.deleted", "customer", customer_id, company=customer.company_name)
            db.delete(customer)
