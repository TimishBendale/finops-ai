"""Financial health score: an application-defined indicator, not a credit rating."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from backend.app.core.permissions import Permission
from backend.app.models import Invoice
from backend.app.repositories.finance import BILLED_STATES, date_between
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.context import RequestContext
from backend.app.utils.dates import DateRange, add_months, today
from backend.app.utils.money import ZERO, money

DISCLAIMER = "This score is calculated by FinOps AI from your own records. It is not a credit rating."
DEFAULT_WEIGHTS = {
    "collection_rate": 30,
    "overdue_ratio": 25,
    "cash_flow_stability": 20,
    "expense_trend": 15,
    "customer_concentration": 10,
}
# factor -> (label, value that scores 0, value that scores 100), all in percent
SCALES = {
    "collection_rate": ("Collection rate", 60, 95),
    "overdue_ratio": ("Overdue share of receivables", 60, 0),
    "cash_flow_stability": ("Months with positive cash flow", 0, 100),
    "expense_trend": ("Expense growth", 30, 0),
    "customer_concentration": ("Share of the largest customer", 70, 20),
}
SUGGESTIONS = {
    "collection_rate": "Follow up earlier: send reminders before and right after the due date.",
    "overdue_ratio": "Work through the Collections page, starting with the highest priority invoices.",
    "cash_flow_stability": "Plan larger expenses for months with strong collections.",
    "expense_trend": "Review the categories that rose most on the Expenses page.",
    "customer_concentration": "Reduce dependence on one customer by winning or growing others.",
}
WEAK_BELOW = 60


def scaled(value: Decimal, worst: int, best: int) -> int:
    """Linear score from 0 at ``worst`` to 100 at ``best``, clamped at both ends."""
    share = (value - worst) / Decimal(best - worst)
    return round(min(max(share, Decimal(0)), Decimal(1)) * 100)


def grade(score: int) -> str:
    """Name of a score range."""
    return "Strong" if score >= 80 else "Good" if score >= 60 else "Watch" if score >= 40 else "Weak"


class HealthService:
    """Computes the score from live records on every call."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.analytics = AnalyticsService(ctx)

    def _pct(self, part: Decimal, whole: Decimal) -> Decimal:
        return (part / whole * 100).quantize(Decimal("0.1"))

    def _billed(self, *conditions) -> tuple[Decimal, Decimal]:
        total, paid = self.ctx.db.execute(
            select(func.sum(Invoice.base_total), func.sum(Invoice.base_paid)).where(
                Invoice.organization_id == self.ctx.org_id, Invoice.payment_state.in_(BILLED_STATES), *conditions
            )
        ).one()
        return money(total), money(paid)

    def _measures(self) -> dict[str, tuple[Decimal | None, str]]:
        """``factor -> (value in percent or None, evidence)``."""
        fmt, year = self.ctx.format_money, DateRange(add_months(today(), -12), today())
        result: dict[str, tuple[Decimal | None, str]] = {}

        # Invoices that are not due yet say nothing about collection.
        due = date_between(Invoice.due_date, year.start, today() - timedelta(days=1))
        billed, paid = self._billed(*due)
        result["collection_rate"] = (
            (
                self._pct(paid, billed),
                f"{fmt(paid)} of {fmt(billed)} that fell due since {year.start:%d %b %Y} was paid",
            )
            if billed
            else (None, "No invoice has fallen due yet")
        )

        outstanding, _ = self.analytics.outstanding()
        overdue, count = self.analytics.outstanding(overdue_only=True)
        if outstanding:
            text = f"{fmt(overdue)} of {fmt(outstanding)} outstanding is overdue ({count} invoices)"
            result["overdue_ratio"] = (self._pct(overdue, outstanding), text)
        elif billed:
            result["overdue_ratio"] = (Decimal(0), "Nothing is outstanding")
        else:
            result["overdue_ratio"] = (None, "No invoices yet")

        months = self.analytics.monthly_cash_flow(DateRange(add_months(today(), -6), add_months(today(), 0)))[:-1]
        used = [m for m in months if m["inflow"] or m["outflow"]]
        positive = sum(m["net"] > 0 for m in used)
        result["cash_flow_stability"] = (
            (
                self._pct(Decimal(positive), Decimal(len(used))),
                f"{positive} of the last {len(used)} complete months with activity had more cash in than out",
            )
            if len(used) >= 3
            else (None, "Fewer than three complete months with activity")
        )

        recent = sum((m["outflow"] for m in months[3:]), ZERO)
        before = sum((m["outflow"] for m in months[:3]), ZERO)
        result["expense_trend"] = (
            (
                self._pct(recent - before, before),
                f"{fmt(recent)} in the last three complete months against {fmt(before)} in the three before",
            )
            if before and all(m["outflow"] for m in months[:3])
            else (None, "Fewer than six complete months of expenses")
        )

        top = self.analytics.top_customers(year, limit=1)
        invoiced = self.analytics.invoiced(year)
        result["customer_concentration"] = (
            (
                self._pct(top[0]["invoiced"], invoiced),
                f"{top[0]['customer']} accounts for {fmt(top[0]['invoiced'])} of {fmt(invoiced)} invoiced "
                f"since {year.start:%d %b %Y}",
            )
            if invoiced
            else (None, "No invoices in the last 12 months")
        )
        return result

    def score(self) -> dict:
        """Overall score with every factor explained. Factors without data are left out."""
        self.ctx.require(Permission.DASHBOARD_READ)
        weights = DEFAULT_WEIGHTS | (self.ctx.org_settings.health_weights or {})
        measures = self._measures()
        usable = sum(weights[key] for key, (value, _) in measures.items() if value is not None)
        factors, total = [], Decimal(0)
        for key, (value, evidence) in measures.items():
            label, worst, best = SCALES[key]
            points = None if value is None else scaled(value, worst, best)
            share = Decimal(weights[key]) / usable * 100 if usable and points is not None else Decimal(0)
            total += share * (points or 0) / 100
            factors.append(
                {
                    "key": key,
                    "label": label,
                    "value": value,
                    "score": points,
                    "weight": weights[key],
                    "effective_weight": round(float(share), 1),
                    "contribution": round(float(share * (points or 0) / 100), 1),
                    "evidence": evidence,
                    "scale": f"{worst}% scores 0, {best}% scores 100",
                    "suggestion": SUGGESTIONS[key] if points is not None and points < WEAK_BELOW else None,
                }
            )
        result = round(total) if usable else None
        weak = sorted((f for f in factors if f["suggestion"]), key=lambda f: f["score"])
        return {
            "score": result,
            "grade": grade(result) if result is not None else "Not enough data",
            "as_of": today(),
            "factors": factors,
            "suggestions": [f"{f['label']}: {f['suggestion']}" for f in weak],
            "disclaimer": DISCLAIMER,
        }
