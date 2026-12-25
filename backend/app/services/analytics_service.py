"""Dashboard metrics and financial analysis. Every figure comes from a query."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import extract, func, select

from backend.app.core.permissions import Permission
from backend.app.models import Customer, Expense, Invoice, Payment
from backend.app.models.enums import CustomerStatus, PaymentStatus
from backend.app.repositories import ExpenseRepository, InvoiceRepository, PaymentRepository
from backend.app.repositories.finance import BILLED_STATES, OPEN_STATES, date_between
from backend.app.services.context import RequestContext
from backend.app.services.invoice_service import AGING_BUCKETS, aging_bucket
from backend.app.utils.dates import DateRange, Period, add_months, month_keys, resolve_period, today
from backend.app.utils.money import ZERO, money, percent


class AnalyticsService:
    """Read-only financial aggregates."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self.org = ctx.org_id
        self.invoices = InvoiceRepository(ctx.db, ctx.org_id)

    def resolve(self, period: Period, start: date | None = None, end: date | None = None) -> DateRange:
        """Resolve a period using the organization's fiscal calendar."""
        return resolve_period(period, start, end, self.ctx.org_settings.fiscal_year_start_month)

    # -- scalar sums ---------------------------------------------------------
    def _sum(self, column, *conditions) -> Decimal:
        return money(self.db.scalar(select(func.sum(column)).where(*conditions)))

    def invoiced(self, rng: DateRange) -> Decimal:
        """Total of issued (non-draft, non-cancelled) invoices."""
        return self._sum(
            Invoice.base_total,
            Invoice.organization_id == self.org,
            Invoice.payment_state.in_(BILLED_STATES),
            *date_between(Invoice.issue_date, *rng),
        )

    def received(self, rng: DateRange) -> Decimal:
        """Completed payments by payment date."""
        return self._sum(
            Payment.base_amount,
            Payment.organization_id == self.org,
            Payment.status == PaymentStatus.COMPLETED.value,
            *date_between(Payment.payment_date, *rng),
        )

    def spent(self, rng: DateRange) -> Decimal:
        """Expenses by expense date."""
        return self._sum(
            Expense.base_amount, Expense.organization_id == self.org, *date_between(Expense.expense_date, *rng)
        )

    def outstanding(self, overdue_only: bool = False) -> tuple[Decimal, int]:
        """Open balance and invoice count as of today."""
        conditions = [Invoice.organization_id == self.org, Invoice.payment_state.in_(OPEN_STATES)]
        if overdue_only:
            conditions.append(Invoice.due_date < today())
        total, count = self.db.execute(
            select(func.sum(Invoice.base_total - Invoice.base_paid), func.count()).where(*conditions)
        ).one()
        return money(total), count

    def _history_covers(self, start: date) -> bool:
        """Whether records reach back to ``start``; otherwise comparisons would mislead."""
        firsts = [
            self.db.scalar(select(func.min(column)).where(model.organization_id == self.org))
            for model, column in ((Invoice, Invoice.issue_date), (Expense, Expense.expense_date))
        ]
        known = [first for first in firsts if first is not None]
        return bool(known) and min(known) <= start

    # -- dashboard -------------------------------------------------------------
    def summary(self, rng: DateRange) -> dict:
        """KPI values for a range, with the preceding range for comparison."""
        self.ctx.require(Permission.DASHBOARD_READ)
        previous = rng.previous()
        invoiced, received, spent = self.invoiced(rng), self.received(rng), self.spent(rng)
        prev_received, prev_spent = self.received(previous), self.spent(previous)
        outstanding, open_count = self.outstanding()
        overdue, overdue_count = self.outstanding(overdue_only=True)
        collected = self._sum(
            Invoice.base_paid,
            Invoice.organization_id == self.org,
            Invoice.payment_state.in_(BILLED_STATES),
            *date_between(Invoice.issue_date, *rng),
        )
        active = self.db.scalar(
            select(func.count()).where(
                Customer.organization_id == self.org, Customer.status == CustomerStatus.ACTIVE.value
            )
        )
        return {
            "start_date": rng.start,
            "end_date": rng.end,
            "currency_code": self.ctx.org_settings.currency_code,
            "total_invoiced": invoiced,
            "total_received": received,
            "outstanding_balance": outstanding,
            "open_invoices": open_count,
            "overdue_amount": overdue,
            "overdue_invoices": overdue_count,
            "total_expenses": spent,
            "net_cash_flow": received - spent,
            "exchange_gain_loss": self._sum(
                Payment.exchange_difference,
                Payment.organization_id == self.org,
                Payment.status == PaymentStatus.COMPLETED.value,
                *date_between(Payment.payment_date, *rng),
            ),
            "collection_rate": percent(collected, invoiced),
            "active_customers": active,
            "previous": {
                "start_date": previous.start,
                "end_date": previous.end,
                "is_comparable": self._history_covers(previous.start),
                "total_invoiced": self.invoiced(previous),
                "total_received": prev_received,
                "total_expenses": prev_spent,
                "net_cash_flow": prev_received - prev_spent,
            },
        }

    def _monthly(self, amount, day, *conditions) -> dict[str, Decimal]:
        year, month = extract("year", day), extract("month", day)
        rows = self.db.execute(select(year, month, func.sum(amount)).where(*conditions).group_by(year, month))
        return {f"{int(y):04d}-{int(m):02d}": money(total) for y, m, total in rows}

    def monthly_cash_flow(self, rng: DateRange) -> list[dict]:
        """Invoiced, inflow, outflow and net per calendar month."""
        self.ctx.require(Permission.DASHBOARD_READ)
        invoiced = self._monthly(
            Invoice.base_total,
            Invoice.issue_date,
            Invoice.organization_id == self.org,
            Invoice.payment_state.in_(BILLED_STATES),
            *date_between(Invoice.issue_date, *rng),
        )
        inflow = self._monthly(
            Payment.base_amount,
            Payment.payment_date,
            Payment.organization_id == self.org,
            Payment.status == PaymentStatus.COMPLETED.value,
            *date_between(Payment.payment_date, *rng),
        )
        outflow = self._monthly(
            Expense.base_amount,
            Expense.expense_date,
            Expense.organization_id == self.org,
            *date_between(Expense.expense_date, *rng),
        )
        return [
            {
                "month": key,
                "invoiced": invoiced.get(key, ZERO),
                "inflow": inflow.get(key, ZERO),
                "outflow": outflow.get(key, ZERO),
                "net": inflow.get(key, ZERO) - outflow.get(key, ZERO),
            }
            for key in month_keys(rng)
        ]

    def analytics(self, rng: DateRange) -> dict:
        """Everything the dashboard charts need."""
        self.ctx.require(Permission.DASHBOARD_READ)
        return {
            "status_distribution": self.status_distribution(rng),
            "customer_outstanding": self.customer_outstanding(limit=10),
            "payment_methods": self.payment_methods(rng),
            "aging": self.aging()["buckets"],
            "recent_transactions": self.recent_transactions(rng),
            "top_customers": self.top_customers(rng),
            "expense_categories": self.expenses_by_category(rng),
        }

    def status_distribution(self, rng: DateRange) -> list[dict]:
        """Invoice count and value per displayed status."""
        groups: dict[str, list] = defaultdict(lambda: [0, ZERO])
        rows = self.db.execute(
            select(Invoice.payment_state, Invoice.due_date, func.count(), func.sum(Invoice.base_total))
            .where(Invoice.organization_id == self.org, *date_between(Invoice.issue_date, *rng))
            .group_by(Invoice.payment_state, Invoice.due_date)
        )
        for state, due, count, total in rows:
            status = "Overdue" if state in OPEN_STATES and due < today() else state
            groups[status][0] += count
            groups[status][1] += money(total)
        return [{"status": s, "count": c, "amount": a} for s, (c, a) in sorted(groups.items())]

    def payment_methods(self, rng: DateRange) -> list[dict]:
        """Completed payments grouped by method."""
        rows = self.db.execute(
            select(Payment.payment_method, func.count(), func.sum(Payment.base_amount))
            .where(
                Payment.organization_id == self.org,
                Payment.status == PaymentStatus.COMPLETED.value,
                *date_between(Payment.payment_date, *rng),
            )
            .group_by(Payment.payment_method)
        )
        result = [{"method": m, "count": c, "amount": money(a)} for m, c, a in rows]
        return sorted(result, key=lambda row: row["amount"], reverse=True)

    def customer_outstanding(self, limit: int | None = 10, issued: DateRange | None = None) -> list[dict]:
        """Customers ordered by open balance, optionally only for invoices issued in a range."""
        groups: dict[int, dict] = {}
        for invoice in self.invoices.open_invoices():
            if issued and not issued.start <= invoice.issue_date <= issued.end:
                continue
            row = groups.setdefault(
                invoice.customer_id,
                {
                    "customer_id": invoice.customer_id,
                    "customer": invoice.customer_name,
                    "open_invoices": 0,
                    "outstanding": ZERO,
                    "overdue": ZERO,
                    "max_days_overdue": 0,
                },
            )
            row["open_invoices"] += 1
            row["outstanding"] += invoice.base_balance
            if invoice.days_overdue:
                row["overdue"] += invoice.base_balance
                row["max_days_overdue"] = max(row["max_days_overdue"], invoice.days_overdue)
        return sorted(groups.values(), key=lambda r: r["outstanding"], reverse=True)[:limit]

    def aging(self) -> dict:
        """Receivables aging by bucket and by customer, as of today."""
        self.ctx.require(Permission.INVOICE_READ)
        buckets = {name: {"bucket": name, "count": 0, "amount": ZERO} for name in AGING_BUCKETS}
        customers: dict[int, dict] = {}  # by id, because two customers may share a name
        for invoice in self.invoices.open_invoices():
            name = aging_bucket(invoice.due_date)
            buckets[name]["count"] += 1
            buckets[name]["amount"] += invoice.base_balance
            row = customers.setdefault(
                invoice.customer_id,
                {"customer": invoice.customer_name, **dict.fromkeys(AGING_BUCKETS, ZERO), "total": ZERO},
            )
            row[name] += invoice.base_balance
            row["total"] += invoice.base_balance
        ordered = sorted(customers.values(), key=lambda r: r["total"], reverse=True)
        return {"buckets": list(buckets.values()), "customers": ordered}

    def recent_transactions(self, rng: DateRange, limit: int = 10) -> list[dict]:
        """Latest payments and expenses combined."""
        payments = PaymentRepository(self.db, self.org)
        expenses = ExpenseRepository(self.db, self.org)
        paid, _ = payments.search(
            payments.filters(status=PaymentStatus.COMPLETED.value, start=rng.start, end=rng.end),
            page_size=limit,
        )
        spent, _ = expenses.search(expenses.filters(start=rng.start, end=rng.end), page_size=limit)
        rows = [
            {
                "date": p.payment_date,
                "type": "Payment",
                "party": p.customer_name,
                "reference": p.invoice_number,
                "amount": p.base_amount,
            }
            for p in paid
        ] + [
            {
                "date": e.expense_date,
                "type": "Expense",
                "party": e.vendor,
                "reference": e.category,
                "amount": -e.base_amount,
            }
            for e in spent
        ]
        return sorted(rows, key=lambda r: r["date"], reverse=True)[:limit]

    def top_customers(self, rng: DateRange, limit: int = 5) -> list[dict]:
        """Customers ranked by invoiced amount."""
        total = func.sum(Invoice.base_total)
        rows = self.db.execute(
            select(Customer.id, Customer.company_name, func.count(), total, func.sum(Invoice.base_paid))
            .join(Customer, Customer.id == Invoice.customer_id)
            .where(
                Invoice.organization_id == self.org,
                Invoice.payment_state.in_(BILLED_STATES),
                *date_between(Invoice.issue_date, *rng),
            )
            .group_by(Customer.id, Customer.company_name)
            .order_by(total.desc())
            .limit(limit)
        )
        return [
            {"customer_id": cid, "customer": name, "invoices": count, "invoiced": money(invoiced), "paid": money(paid)}
            for cid, name, count, invoiced, paid in rows
        ]

    # -- expenses ----------------------------------------------------------------
    def expenses_by_category(self, rng: DateRange) -> list[dict]:
        """Expense totals per category, largest first."""
        self.ctx.require(Permission.EXPENSE_READ)
        rows = self.db.execute(
            select(Expense.category, func.count(), func.sum(Expense.base_amount))
            .where(Expense.organization_id == self.org, *date_between(Expense.expense_date, *rng))
            .group_by(Expense.category)
        )
        result = [{"category": c, "count": n, "amount": money(a)} for c, n, a in rows]
        return sorted(result, key=lambda row: row["amount"], reverse=True)

    def expense_changes(self, baseline_months: int = 3) -> dict:
        """Last complete month versus the monthly average of the months before it."""
        self.ctx.require(Permission.EXPENSE_READ)
        latest = self.resolve(Period.PREVIOUS_MONTH)
        baseline = DateRange(add_months(latest.start, -baseline_months), latest.previous().end)
        before = {r["category"]: r["amount"] for r in self.expenses_by_category(baseline)}
        now = {r["category"]: r["amount"] for r in self.expenses_by_category(latest)}
        rows = []
        for category in sorted(before.keys() | now.keys()):
            average = money(before.get(category, ZERO) / baseline_months)
            amount = now.get(category, ZERO)
            change = amount - average
            rows.append(
                {
                    "category": category,
                    "latest_month": amount,
                    "baseline_average": average,
                    "change": change,
                    "change_pct": percent(change, average) if average else None,
                    "significant": bool(change > 0 and (not average or change / average >= Decimal("0.25"))),
                }
            )
        rows.sort(key=lambda r: r["change"], reverse=True)
        return {"month": f"{latest.start:%Y-%m}", "baseline_months": baseline_months, "categories": rows}
