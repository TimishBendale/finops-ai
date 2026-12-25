"""Tools available to the agents.

Security model
--------------
* Tools call the same services as the REST API, so permissions and tenant
  isolation are enforced again inside every call.
* The organization comes from the authenticated context. No tool accepts an
  organization id, and no tool accepts SQL.
* No tool changes invoices, payments or expenses. ``reconcile_transactions``
  only stores *proposals*, which a human must approve.
* Arguments are validated by Pydantic before the function runs.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from backend.app.core.errors import BusinessRuleError, NotFoundError
from backend.app.core.permissions import Permission
from backend.app.models import Customer, Invoice
from backend.app.models.enums import ExpenseCategory, InvoiceStatus, ReconciliationStatus
from backend.app.repositories import CustomerRepository
from backend.app.schemas.operations import ScenarioRequest
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.anomaly_service import DISCLAIMER, AnomalyService
from backend.app.services.collections_service import CollectionsService
from backend.app.services.context import RequestContext
from backend.app.services.forecast_service import ForecastService
from backend.app.services.health_service import HealthService
from backend.app.services.invoice_service import InvoiceService
from backend.app.services.payment_service import PaymentService
from backend.app.services.reconciliation_service import ReconciliationService
from backend.app.services.report_service import ReportService, ReportType, invoice_row, payment_row
from backend.app.services.scenario_service import ScenarioService
from backend.app.utils.dates import DateRange, Period, add_months, today
from backend.app.utils.money import ZERO, percent
from backend.app.utils.text import clean_text, name_similarity


class ToolArgs(BaseModel):
    """Base for argument schemas; unknown arguments are rejected."""

    model_config = ConfigDict(extra="forbid")


class NoArgs(ToolArgs):
    pass


class PeriodArgs(ToolArgs):
    period: Period = Field(Period.CURRENT_MONTH, description="Named period; use 'custom' with dates")
    start_date: date | None = None
    end_date: date | None = None


class InvoiceListArgs(ToolArgs):
    status: InvoiceStatus | None = None
    open_only: bool = Field(False, description="Only invoices that still await payment")
    above: Decimal | None = Field(None, ge=0, description="Only balances greater than this amount")
    partially_paid: bool = Field(False, description="Only partially paid invoices, overdue or not")
    due_within_days: int | None = Field(None, ge=0, le=365, description="Only open invoices due from today on")
    customer: str | None = Field(None, max_length=200, description="Company name")
    limit: int = Field(25, ge=1, le=100)


class ExpenseArgs(PeriodArgs):
    category: ExpenseCategory | None = Field(None, description="Only this category")


class InvoiceArgs(ToolArgs):
    invoice: str = Field(max_length=40, description="Numeric id or number such as INV-2026-0001")


class OverdueArgs(ToolArgs):
    min_days: int = Field(1, ge=1, le=3650, description="Minimum days past the due date")
    limit: int = Field(100, ge=1, le=200)


class CustomerBalanceArgs(ToolArgs):
    customer: str | None = Field(None, max_length=200, description="Company name; omit for a ranking")
    limit: int = Field(10, ge=1, le=100)
    overdue_only: bool = False
    above: Decimal | None = Field(None, ge=0, description="Only balances greater than this amount")
    issued_in: Period | None = Field(None, description="Only invoices issued in this period (not 'custom')")


class CustomerArgs(ToolArgs):
    customer: str = Field(max_length=200, description="Company name")
    limit: int = Field(20, ge=1, le=100)


class BehaviourArgs(ToolArgs):
    customer: str | None = Field(None, max_length=200, description="Company name; omit for all customers")


class PriorityArgs(ToolArgs):
    limit: int = Field(10, ge=1, le=100)


class ScenarioArgs(ScenarioRequest):
    """The same validated assumptions as the What-if page."""


class RecentPaymentsArgs(PeriodArgs):
    limit: int = Field(10, ge=1, le=100)


class ForecastArgs(ToolArgs):
    horizon_days: int = Field(30, ge=1, le=90)


class ReminderArgs(ToolArgs):
    customer: str | None = Field(None, max_length=200, description="Company name; omit for the top debtors")
    limit: int = Field(3, ge=1, le=10, description="How many customers when none is named")


class ReportArgs(PeriodArgs):
    report_type: Literal[
        "invoices",
        "payments",
        "outstanding",
        "aging",
        "cash-flow",
        "income-expense",
        "expenses",
        "performance",
        "top-customers",
    ]
    limit: int = Field(5, ge=1, le=50, description="Row limit for top-customers")


def to_jsonable(value: Any) -> Any:
    """Convert service output to JSON types. Amounts keep their exact two decimals."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return to_jsonable(value.model_dump())
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, str):
        return clean_text(value, 4000) if "\n" not in value else value
    return value


class FinancialTools:
    """Implements the tools for one authenticated request."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.analytics = AnalyticsService(ctx)

    # -- helpers -----------------------------------------------------------
    def _range(self, period: Period, start: date | None, end: date | None) -> DateRange:
        try:
            return self.analytics.resolve(period, start, end)
        except ValueError as exc:
            raise BusinessRuleError(str(exc)) from exc

    def _customer(self, name: str) -> Customer:
        """Best match for a company name within the organization."""
        self.ctx.require(Permission.CUSTOMER_READ)
        repo = CustomerRepository(self.ctx.db, self.ctx.org_id)
        customers, _ = repo.search([], page_size=None)
        scored = [(name_similarity(name, c.company_name), c) for c in customers]
        score, best = max(scored, key=lambda pair: pair[0], default=(0.0, None))
        if best is None or score < 0.6:
            raise NotFoundError(f"No customer matching '{clean_text(name, 60)}' was found.")
        return best

    # -- invoices ------------------------------------------------------------
    def get_all_invoices(
        self,
        status=None,
        partially_paid=False,
        customer=None,
        limit=25,
        open_only=False,
        above=None,
        due_within_days=None,
    ) -> dict:
        """List invoices, optionally by status, customer, balance or how soon they fall due."""
        service = InvoiceService(self.ctx)
        customer_id = self._customer(customer).id if customer else None
        # A late partial payment is displayed as Overdue, but it is still partially paid.
        if partially_paid or status == InvoiceStatus.PARTIALLY_PAID:
            self.ctx.require(Permission.INVOICE_READ)
            rows = [
                i for i in service.repo.open_invoices(customer_id) if i.payment_state == InvoiceStatus.PARTIALLY_PAID
            ]
        else:
            rows, _ = service.list(status=status, customer_id=customer_id, page_size=None)
        if open_only:
            rows = [i for i in rows if i.is_open]
        if above is not None:
            rows = [i for i in rows if i.base_balance > above]
        due_by = None
        if due_within_days is not None:
            due_by = today() + timedelta(days=due_within_days)
            rows = sorted((i for i in rows if i.is_open and today() <= i.due_date <= due_by), key=lambda i: i.due_date)
        balance = sum((i.base_balance for i in rows), ZERO)
        return {
            "count": len(rows),
            "status": status,
            "due_by": due_by,
            "total_amount": sum((i.base_total for i in rows), ZERO),
            "total_balance": balance,
            "invoices": [invoice_row(i) for i in rows[:limit]],
        }

    def get_invoice_by_id(self, invoice: str) -> dict:
        """Details of one invoice by id or invoice number."""
        service = InvoiceService(self.ctx)
        self.ctx.require(Permission.INVOICE_READ)
        found: Invoice | None = (
            service.repo.find(int(invoice))
            if invoice.isdigit() and len(invoice) < 10
            else service.repo.by_number(invoice.strip())
        )
        if found is None:
            raise NotFoundError(f"Invoice '{clean_text(invoice, 40)}' was not found.")
        return {
            **invoice_row(found),
            "items": [
                {
                    "description": i.description,
                    "quantity": i.quantity,
                    "unit_price": i.unit_price,
                    "line_total": i.line_total,
                }
                for i in found.items
            ],
            "payments": [payment_row(p) for p in found.payments],
        }

    def get_overdue_invoices(self, min_days: int = 1, limit: int = 100) -> dict:
        """Overdue invoices with days late and the total overdue amount."""
        rows = InvoiceService(self.ctx).overdue(min_days)
        return {
            "min_days": min_days,
            "count": len(rows),
            "total_overdue": sum((i.base_balance for i in rows), ZERO),
            "customers": len({i.customer_id for i in rows}),
            "invoices": [invoice_row(i) for i in rows[:limit]],
        }

    # -- customers -------------------------------------------------------------
    def get_customer_balance(self, customer=None, limit=10, overdue_only=False, above=None, issued_in=None) -> dict:
        """Outstanding and overdue balance for one customer, or a ranking of debtors."""
        self.ctx.require(Permission.CUSTOMER_READ)
        issued = self._range(Period(issued_in), None, None) if issued_in else None
        rows = self.analytics.customer_outstanding(limit=None, issued=issued)
        if customer:
            match = self._customer(customer)
            own = [r for r in rows if r["customer_id"] == match.id]
            empty = {
                "customer": match.company_name,
                "open_invoices": 0,
                "outstanding": ZERO,
                "overdue": ZERO,
                "max_days_overdue": 0,
            }
            return {"scope": "customer", "customers": own or [empty]}
        if overdue_only:
            rows = sorted((r for r in rows if r["overdue"] > 0), key=lambda r: r["overdue"], reverse=True)
        scope = "overdue" if overdue_only else "outstanding"
        if above is not None:
            rows = [r for r in rows if r[scope] > above]
        return {
            "scope": scope,
            "count": len(rows),
            "above": above,
            "start": issued.start if issued else None,
            "end": issued.end if issued else None,
            "total": sum((r[scope] for r in rows), ZERO),
            "customers": rows[:limit],
        }

    def get_payment_behaviour(self, customer: str | None = None) -> dict:
        """How reliably customers pay: average delay, on-time share, pattern and trend."""
        match = self._customer(customer) if customer else None
        result = CollectionsService(self.ctx).behaviour(match.id if match else None)
        return result | {"customer": match.company_name if match else None}

    def prioritize_collections(self, limit: int = 10) -> dict:
        """Overdue invoices in the order to collect them, with an explained score."""
        return CollectionsService(self.ctx).priorities(limit)

    def get_customer_payment_history(self, customer: str, limit: int = 20) -> dict:
        """Payments made by one customer, newest first."""
        match = self._customer(customer)
        rows, total = PaymentService(self.ctx).list(customer_id=match.id, page_size=limit)
        return {"customer": match.company_name, "count": total, "payments": [payment_row(p) for p in rows]}

    def get_total_outstanding(self) -> dict:
        """Total open balance and how much of it is overdue."""
        self.ctx.require(Permission.INVOICE_READ)
        outstanding, count = self.analytics.outstanding()
        overdue, overdue_count = self.analytics.outstanding(overdue_only=True)
        return {
            "outstanding": outstanding,
            "open_invoices": count,
            "overdue": overdue,
            "overdue_invoices": overdue_count,
            "as_of": today(),
        }

    # -- payments, expenses and cash --------------------------------------------
    def get_recent_payments(self, period=Period.CURRENT_MONTH, start_date=None, end_date=None, limit=10) -> dict:
        """Total collected in a period and the latest payments."""
        self.ctx.require(Permission.PAYMENT_READ)
        rng = self._range(period, start_date, end_date)
        rows, count = PaymentService(self.ctx).list(status="Completed", start=rng.start, end=rng.end, page_size=limit)
        return {
            "start": rng.start,
            "end": rng.end,
            "total_received": self.analytics.received(rng),
            "count": count,
            "payments": [payment_row(p) for p in rows],
        }

    def get_expense_summary(self, period=Period.CURRENT_MONTH, start_date=None, end_date=None, category=None) -> dict:
        """Expense total and breakdown by category, or the total of one category."""
        rng = self._range(period, start_date, end_date)
        categories = self.analytics.expenses_by_category(rng)
        if category:
            categories = [c for c in categories if c["category"] == category]
        return {
            "start": rng.start,
            "end": rng.end,
            "category": category,
            "total_expenses": sum((c["amount"] for c in categories), ZERO),
            "count": sum(c["count"] for c in categories),
            "categories": categories,
        }

    def get_expense_changes(self) -> dict:
        """Expense categories that rose or fell versus their three-month average."""
        return self.analytics.expense_changes()

    def calculate_net_cash_flow(self, period=Period.LAST_12_MONTHS, start_date=None, end_date=None) -> dict:
        """Monthly inflow, outflow and net cash flow."""
        rng = self._range(period, start_date, end_date)
        months = self.analytics.monthly_cash_flow(rng)
        inflow = sum((m["inflow"] for m in months), ZERO)
        outflow = sum((m["outflow"] for m in months), ZERO)
        return {
            "start": rng.start,
            "end": rng.end,
            "total_inflow": inflow,
            "total_outflow": outflow,
            "net_cash_flow": inflow - outflow,
            "months": months,
        }

    def forecast_cash_flow(self, horizon_days: int = 30) -> dict:
        """Estimate future cash balances for up to 90 days."""
        return ForecastService(self.ctx).forecast(horizon_days)

    def simulate_scenario(self, **changes) -> dict:
        """Compare the cash forecast with a what-if scenario. Never changes records."""
        request = ScenarioRequest(**changes)
        if not request.has_changes():
            raise BusinessRuleError(
                "Tell me what should change, for example: what if expenses increase by 20%, revenue falls by 15%, "
                "customers pay 30 days late, or all overdue invoices are collected?"
            )
        return ScenarioService(self.ctx).simulate(request)

    # -- controls ----------------------------------------------------------------
    def reconcile_transactions(self) -> dict:
        """Analyse unmatched bank transactions and propose matches (nothing is applied)."""
        service = ReconciliationService(self.ctx)
        run = service.analyze()
        suggested, count = service.history(ReconciliationStatus.SUGGESTED.value, page_size=100)
        review, review_count = service.history(ReconciliationStatus.NEEDS_REVIEW.value, page_size=100)
        duplicates, duplicate_count = service.history(ReconciliationStatus.DUPLICATE.value, page_size=100)

        def flat(record) -> dict:
            return {
                "record_id": record.id,
                "transaction": record.bank_transaction.external_id,
                "date": record.bank_transaction.transaction_date,
                "amount": record.bank_transaction.amount,
                "currency": record.bank_transaction.currency,
                "party": record.bank_transaction.customer_name or record.bank_transaction.description,
                "proposed_action": record.proposed_action,
                "confidence": record.confidence,
                "status": record.status,
                "reasons": "; ".join(record.reasons),
            }

        return {
            "newly_analyzed": run["analyzed"],
            "suggested": count,
            "needs_review": review_count,
            "duplicates": duplicate_count,
            "unmatched": service.status_counts()[ReconciliationStatus.UNMATCHED.value],
            "suggested_totals": {
                code: sum((r.bank_transaction.amount for r in suggested if r.bank_transaction.currency == code), ZERO)
                for code in sorted({r.bank_transaction.currency for r in suggested})
            },
            "proposals": [flat(r) for r in [*suggested, *review, *duplicates]],
        }

    def detect_duplicate_payments(self) -> dict:
        """Payments that may have been recorded twice."""
        flags = AnomalyService(self.ctx).duplicate_payments()
        return {"count": len(flags), "flags": flags, "disclaimer": DISCLAIMER}

    def detect_anomalies(self) -> dict:
        """Run all anomaly rules on the last 12 months."""
        return AnomalyService(self.ctx).detect_all()

    def generate_payment_reminder(self, customer: str | None = None, limit: int = 3) -> dict:
        """Draft payment reminders. Drafts are shown to the user and never sent."""
        overdue = InvoiceService(self.ctx).overdue()
        if customer:
            match = self._customer(customer)
            ids = [match.id]
        else:
            ids = [r["customer_id"] for r in self.get_customer_balance(limit=limit, overdue_only=True)["customers"]]
        drafts = []
        for customer_id in ids:
            invoices = [i for i in overdue if i.customer_id == customer_id]
            if invoices:
                drafts.append(CollectionsService(self.ctx).reminder(invoices))
        return {"count": len(drafts), "customer": match.company_name if customer else None, "drafts": drafts}

    # -- reporting ---------------------------------------------------------------
    def get_dashboard_metrics(self, period=Period.CURRENT_MONTH, start_date=None, end_date=None) -> dict:
        """KPIs for a period with the preceding period for comparison."""
        return self.analytics.summary(self._range(period, start_date, end_date))

    def get_financial_health(self) -> dict:
        """Financial health score from 0 to 100 with the evidence behind each factor."""
        return HealthService(self.ctx).score()

    def compare_periods(self) -> dict:
        """This month to date against the same days of last month."""
        self.ctx.require(Permission.DASHBOARD_READ)
        now = today()
        current = DateRange(now.replace(day=1), now)
        start = add_months(now, -1)
        previous = DateRange(
            start,
            min(date.fromordinal(start.toordinal() + now.day - 1), date.fromordinal(current.start.toordinal() - 1)),
        )
        rows = []
        for label, metric in (
            ("Total invoiced", self.analytics.invoiced),
            ("Payments received", self.analytics.received),
            ("Expenses", self.analytics.spent),
        ):
            rows.append({"metric": label, "current": metric(current), "previous": metric(previous)})
        rows.append(
            {
                "metric": "Net cash flow",
                "current": rows[1]["current"] - rows[2]["current"],
                "previous": rows[1]["previous"] - rows[2]["previous"],
            }
        )
        for row in rows:
            row["change"] = row["current"] - row["previous"]
            row["change_pct"] = percent(row["change"], abs(row["previous"])) if row["previous"] else None
        return {
            "current_start": current.start,
            "current_end": current.end,
            "previous_start": previous.start,
            "previous_end": previous.end,
            "metrics": rows,
        }

    def generate_financial_report(
        self, report_type: str, period=Period.LAST_12_MONTHS, start_date=None, end_date=None, limit=5
    ) -> dict:
        """Build a report; the result includes a link for PDF, Excel or CSV download."""
        rng = self._range(period, start_date, end_date)
        if report_type == "top-customers":
            self.ctx.require(Permission.REPORT_READ)
            return {
                "title": "Top customers",
                "report_type": report_type,
                "start": rng.start,
                "end": rng.end,
                "rows": self.analytics.top_customers(rng, limit),
            }
        report = ReportService(self.ctx).build(ReportType(report_type), rng)
        return {
            "title": report.title,
            "report_type": report_type,
            "start": rng.start,
            "end": rng.end,
            "period": report.period_text,
            "row_count": len(report.rows),
            "totals": report.totals,
            "summary": [{"label": k, "value": v} for k, v in report.summary],
            "rows": report.rows[:25],
        }


TOOL_ARGS: dict[str, type[ToolArgs]] = {
    "get_all_invoices": InvoiceListArgs,
    "get_invoice_by_id": InvoiceArgs,
    "get_overdue_invoices": OverdueArgs,
    "get_customer_balance": CustomerBalanceArgs,
    "get_customer_payment_history": CustomerArgs,
    "get_total_outstanding": NoArgs,
    "get_recent_payments": RecentPaymentsArgs,
    "get_expense_summary": ExpenseArgs,
    "get_expense_changes": NoArgs,
    "calculate_net_cash_flow": PeriodArgs,
    "forecast_cash_flow": ForecastArgs,
    "reconcile_transactions": NoArgs,
    "detect_duplicate_payments": NoArgs,
    "detect_anomalies": NoArgs,
    "generate_payment_reminder": ReminderArgs,
    "generate_financial_report": ReportArgs,
    "get_dashboard_metrics": PeriodArgs,
    "compare_periods": NoArgs,
    "get_payment_behaviour": BehaviourArgs,
    "prioritize_collections": PriorityArgs,
    "simulate_scenario": ScenarioArgs,
    "get_financial_health": NoArgs,
}


def build_tools(ctx: RequestContext) -> dict[str, StructuredTool]:
    """Create LangChain tools bound to one authenticated request."""
    toolbox = FinancialTools(ctx)

    def guarded(function: Callable[..., Any]) -> Callable[..., Any]:
        def run(**kwargs: Any) -> Any:
            ctx.require(Permission.AI_USE)
            return to_jsonable(function(**kwargs))

        return run

    tools = {}
    for name, schema in TOOL_ARGS.items():
        method = getattr(toolbox, name)
        tools[name] = StructuredTool.from_function(
            func=guarded(method),
            name=name,
            description=(method.__doc__ or name).strip(),
            args_schema=schema,
        )
    return tools
