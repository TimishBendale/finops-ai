"""Expense endpoints."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Response

from backend.app.api.dependencies import (
    Context,
    IdempotencyKey,
    Pages,
    Range,
    check_sort,
    report_response,
    require,
)
from backend.app.core.permissions import Permission as P
from backend.app.models.enums import ExpenseCategory, ExpenseStatus
from backend.app.repositories import ExpenseRepository
from backend.app.schemas.common import Page, RecordId
from backend.app.schemas.finance import ExpenseIn, ExpenseOut
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.expense_service import ExpenseService
from backend.app.services.export_service import ExportFormat
from backend.app.services.report_service import list_report

router = APIRouter(prefix="/expenses", tags=["Expenses"])
READ, WRITE = [require(P.EXPENSE_READ)], [require(P.EXPENSE_WRITE)]


@router.get("", response_model=Page[ExpenseOut], dependencies=READ)
def list_expenses(
    ctx: Context,
    paging: Pages,
    search: str | None = None,
    category: ExpenseCategory | None = None,
    status: ExpenseStatus | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Search vendor, description and reference; filter by category, status and date."""
    check_sort(paging, ExpenseRepository.sortable)
    rows, total = ExpenseService(ctx).list(
        search=search, category=category, status=status, start=start_date, end=end_date, **paging.kwargs()
    )
    return paging.result(rows, total)


@router.post("", response_model=ExpenseOut, status_code=201, dependencies=WRITE)
def create_expense(data: ExpenseIn, ctx: Context, idempotency_key: IdempotencyKey = None):
    """Record an expense.

    Send a unique ``Idempotency-Key`` header; repeating the request with the same
    key returns the original expense instead of creating another one.
    """
    return ExpenseService(ctx).create(data, idempotency_key)


@router.get("/analysis", dependencies=READ)
def expense_analysis(ctx: Context, rng: Range):
    """Totals per category and month, plus categories that rose recently."""
    analytics = AnalyticsService(ctx)
    return {
        "start_date": rng.start,
        "end_date": rng.end,
        "total": analytics.spent(rng),
        "by_category": analytics.expenses_by_category(rng),
        "by_month": [{"month": m["month"], "amount": m["outflow"]} for m in analytics.monthly_cash_flow(rng)],
        "changes": analytics.expense_changes(),
    }


@router.get("/export", dependencies=READ)
def export_expenses(
    ctx: Context,
    format: Literal["csv", "xlsx", "pdf"] = "xlsx",
    search: str | None = None,
    category: ExpenseCategory | None = None,
    status: ExpenseStatus | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Download the filtered expense list."""
    rows, _ = ExpenseService(ctx).list(
        search=search, category=category, status=status, start=start_date, end=end_date, page_size=None
    )
    return report_response(list_report(ctx, "Expenses", "expenses", rows), ExportFormat(format))


@router.get("/{expense_id}", response_model=ExpenseOut, dependencies=READ)
def get_expense(expense_id: RecordId, ctx: Context):
    """One expense."""
    return ExpenseService(ctx).get(expense_id)


@router.put("/{expense_id}", response_model=ExpenseOut, dependencies=WRITE)
def update_expense(expense_id: RecordId, data: ExpenseIn, ctx: Context):
    """Edit an expense; approved ones only by administrators."""
    return ExpenseService(ctx).update(expense_id, data)


@router.post("/{expense_id}/approve", response_model=ExpenseOut, dependencies=[require(P.EXPENSE_APPROVE)])
def approve_expense(expense_id: RecordId, ctx: Context):
    """Approve and lock an expense."""
    return ExpenseService(ctx).approve(expense_id)


@router.delete("/{expense_id}", status_code=204, response_class=Response, dependencies=WRITE)
def delete_expense(expense_id: RecordId, ctx: Context):
    """Delete an expense."""
    ExpenseService(ctx).delete(expense_id)
