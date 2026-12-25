"""What-if simulation. Works on copies of the forecast inputs and never writes."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from backend.app.core.errors import BusinessRuleError
from backend.app.core.permissions import Permission
from backend.app.schemas.operations import ScenarioRequest
from backend.app.services.context import RequestContext
from backend.app.services.forecast_service import OVERDUE_COLLECTED_AFTER, ForecastService, compute_forecast
from backend.app.utils.dates import today
from backend.app.utils.money import ZERO, money


def _signed(value: Decimal) -> str:
    return f"{value.normalize():+f}%"


class ScenarioService:
    """Compares the current forecast with a changed one."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx

    def simulate(self, data: ScenarioRequest) -> dict:
        """Run both forecasts on the same starting data and explain the difference."""
        self.ctx.require(Permission.REPORT_READ)
        if not data.has_changes():
            raise BusinessRuleError("Change at least one assumption to simulate a scenario.")
        fmt = self.ctx.format_money
        now = ForecastService(self.ctx).inputs()
        changes, notes = [], []

        expenses = now.monthly_expenses
        if data.expense_change_pct:
            expenses = money(expenses * (1 + data.expense_change_pct / 100))
            changes.append(f"Monthly expenses {_signed(data.expense_change_pct)}")
        if data.monthly_expense_change:
            expenses += data.monthly_expense_change
            word = "more" if data.monthly_expense_change > 0 else "less"
            changes.append(f"{fmt(abs(data.monthly_expense_change))} {word} expenses per month")
        if expenses < 0:
            expenses = ZERO
            notes.append("Expenses cannot fall below zero, so the simulation uses zero.")

        sales = now.monthly_new_sales
        if data.revenue_change_pct:
            sales = money(sales * (1 + data.revenue_change_pct / 100))
            changes.append(f"New sales {_signed(data.revenue_change_pct)}")
        lag = now.collection_lag_days + data.payment_delay_days
        if data.payment_delay_days:
            changes.append(f"Customers pay {data.payment_delay_days} days later")
        if data.revenue_change_pct and lag >= data.horizon_days:
            notes.append(
                f"New sales are collected after about {lag} days, so a change in sales does not reach your cash "
                f"within {data.horizon_days} days. Choose a longer horizon."
            )

        overdue = sum((r.balance for r in now.receivables if r.due_date < now.as_of), ZERO)
        if data.collect_overdue:
            changes.append(f"All overdue invoices ({fmt(overdue)}) are collected within {OVERDUE_COLLECTED_AFTER} days")

        then = replace(
            now,
            monthly_expenses=expenses,
            monthly_new_sales=sales,
            collection_lag_days=lag,
            extra_delay_days=data.payment_delay_days,
            overdue_collected=data.collect_overdue,
        )
        current, projected = compute_forecast(now, data.horizon_days), compute_forecast(then, data.horizon_days)
        before, after = current["milestones"][-1], projected["milestones"][-1]
        rows = [
            {
                "metric": label,
                "current": before[key],
                "scenario": after[key],
                "difference": after[key] - before[key],
            }
            for label, key in (
                ("Cash from open invoices", "scheduled_receivables"),
                ("Cash from new sales", "new_sales_collections"),
                ("Expenses paid", "expected_outflow"),
                (f"Cash in {data.horizon_days} days", "projected_balance"),
            )
        ]
        return {
            "as_of": today(),
            "horizon_days": data.horizon_days,
            "changes": changes,
            "cash_impact": after["projected_balance"] - before["projected_balance"],
            "comparison": rows,
            "series": [
                {"date": a["date"], "current": a["balance"], "scenario": b["balance"]}
                for a, b in zip(current["series"], projected["series"], strict=True)
            ],
            "current": current,
            "scenario": projected,
            "low_cash_threshold": now.low_cash_threshold,
            "assumptions": [
                f"Current expenses are {fmt(now.monthly_expenses)} per month and new sales "
                f"{fmt(now.monthly_new_sales)} per month, both weighted averages of three complete months.",
                "Everything that you did not change stays as in the cash flow forecast.",
                *notes,
            ],
            "notice": "Simulation only. No invoice, payment or expense was changed.",
        }
