"""Expense management."""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.errors import BusinessRuleError, ConflictError
from backend.app.core.permissions import Permission
from backend.app.models import Expense, ReconciliationRecord
from backend.app.models.enums import ExpenseStatus, ReconciliationStatus
from backend.app.repositories import ExpenseRepository
from backend.app.schemas.finance import ExpenseIn
from backend.app.services.context import RequestContext
from backend.app.services.idempotency import fingerprint, first_result
from backend.app.utils.dates import today


class ExpenseService:
    """Create, edit, approve and query expenses."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.repo = ExpenseRepository(ctx.db, ctx.org_id)

    def list(self, *, search=None, category=None, status=None, start=None, end=None, **paging):
        """Filtered page of expenses as ``(rows, total)``."""
        self.ctx.require(Permission.EXPENSE_READ)
        return self.repo.search(self.repo.filters(search, category, status, start, end), **paging)

    def get(self, expense_id: int) -> Expense:
        """One expense."""
        self.ctx.require(Permission.EXPENSE_READ)
        return self.repo.get(expense_id)

    def _editable(self, expense_id: int) -> Expense:
        self.ctx.require(Permission.EXPENSE_WRITE)
        expense = self.repo.get(expense_id)
        if expense.status == ExpenseStatus.APPROVED and not self.ctx.can(Permission.EXPENSE_APPROVE):
            raise ConflictError("Approved expenses can only be changed by an administrator.")
        return expense

    def _values(self, data: ExpenseIn, current: Expense | None = None) -> dict:
        if data.expense_date > today():
            raise BusinessRuleError("The expense date cannot be in the future.")
        currency = data.currency or (current.currency if current else None)
        rate = data.exchange_rate
        if rate is None and current and currency == current.currency:
            rate = current.exchange_rate
        currency, rate = self.ctx.exchange(currency, rate)
        return data.model_dump() | {
            "currency": currency,
            "exchange_rate": rate,
            "category": data.category.value,
            "payment_method": data.payment_method.value,
        }

    def create(self, data: ExpenseIn, idempotency_key: str | None = None) -> Expense:
        """Record an expense; retries with the same key are harmless."""
        self.ctx.require(Permission.EXPENSE_WRITE)
        digest = fingerprint(data) if idempotency_key else None
        if existing := first_result(self.repo, idempotency_key, digest):
            return existing
        values = self._values(data) | {"idempotency_key": idempotency_key, "request_hash": digest}
        try:
            with self.ctx.transaction():
                expense = self.repo.add(Expense(**values, created_by_id=self.ctx.user.id))
                self.ctx.audit("expense.created", "expense", expense.id, vendor=expense.vendor, amount=expense.amount)
        except IntegrityError:
            # Two copies of one request arrived together; the other one won.
            if existing := first_result(self.repo, idempotency_key, digest):
                return existing
            raise
        return expense

    def update(self, expense_id: int, data: ExpenseIn) -> Expense:
        """Replace an expense's details."""
        expense = self._editable(expense_id)
        values = self._values(data, expense)
        with self.ctx.transaction() as db:
            changed = (values["amount"], values["currency"]) != (expense.amount, expense.currency)
            if changed and self._is_reconciled(expense, db):
                raise ConflictError("The amount of an expense matched to a bank transaction cannot be changed.")
            old_amount = expense.amount
            for key, value in values.items():
                setattr(expense, key, value)
            self.ctx.audit("expense.updated", "expense", expense.id, old_amount=old_amount, new_amount=data.amount)
        return expense

    @staticmethod
    def _is_reconciled(expense: Expense, db: Session) -> bool:
        matched = {"expense_id": expense.id, "status": ReconciliationStatus.MATCHED.value}
        return db.query(ReconciliationRecord.id).filter_by(**matched).first() is not None

    def approve(self, expense_id: int) -> Expense:
        """Approve and lock an expense."""
        self.ctx.require(Permission.EXPENSE_APPROVE)
        expense = self.repo.get(expense_id)
        if expense.status == ExpenseStatus.APPROVED:
            raise ConflictError("This expense is already approved.")
        with self.ctx.transaction():
            expense.status = ExpenseStatus.APPROVED.value
            self.ctx.audit("expense.approved", "expense", expense.id, amount=expense.amount)
        return expense

    def delete(self, expense_id: int) -> None:
        """Delete an expense that is not part of a reconciliation."""
        expense = self._editable(expense_id)
        with self.ctx.transaction() as db:
            linked = db.query(ReconciliationRecord.id).filter_by(expense_id=expense.id).first()
            if linked:
                raise ConflictError("This expense is linked to a bank transaction.")
            self.ctx.audit("expense.deleted", "expense", expense.id, vendor=expense.vendor, amount=expense.amount)
            db.delete(expense)
