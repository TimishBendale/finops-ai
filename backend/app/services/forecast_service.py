"""Explainable cash-flow forecasting.

Inflows come from two *disjoint* sources, which is what prevents double counting:

1. Receivables already on the books: each open invoice is scheduled once at its
   due date plus the usual payment delay, weighted by a collection probability.
2. Future sales: invoices that do not exist yet. Their cash can only start to
   arrive after the average issue-to-payment lag.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from backend.app.core.permissions import Permission
from backend.app.models.enums import InvoiceStatus
from backend.app.repositories import InvoiceRepository, PaymentRepository
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.context import RequestContext
from backend.app.services.invoice_service import aging_bucket
from backend.app.utils.dates import DateRange, add_months, month_end, today
from backend.app.utils.money import ZERO, money

DAYS_PER_MONTH = Decimal("30.44")
HORIZONS = (7, 30, 60, 90)
OVERDUE_COLLECTED_AFTER = 7  # days, in the "collect everything overdue" scenario
MONTH_WEIGHTS = (3, 2, 1)  # most recent complete month first

# bucket -> (probability of collection, days from today if already past its expected date)
COLLECTION_RULES: dict[str, tuple[Decimal, int]] = {
    "Current": (Decimal("0.95"), 7),
    "1-30 days": (Decimal("0.85"), 14),
    "31-60 days": (Decimal("0.65"), 30),
    "61-90 days": (Decimal("0.45"), 45),
    "Over 90 days": (Decimal("0.20"), 75),
}


@dataclass(frozen=True)
class Receivable:
    """An open invoice as seen by the forecast."""

    number: str
    due_date: date
    balance: Decimal


@dataclass(frozen=True)
class ForecastInputs:
    """Everything the calculation depends on; no database access beyond this point."""

    as_of: date
    opening_balance: Decimal
    receivables: list[Receivable]
    average_delay_days: int
    collection_lag_days: int
    monthly_new_sales: Decimal
    collection_rate: Decimal
    monthly_expenses: Decimal
    low_cash_threshold: Decimal
    # What-if assumptions; the ordinary forecast leaves them at their defaults.
    extra_delay_days: int = 0
    overdue_collected: bool = False


def weighted_average(values: list[Decimal]) -> Decimal:
    """Weighted moving average of up to three months, most recent first."""
    pairs = list(zip(values, MONTH_WEIGHTS, strict=False))
    if not pairs:
        return ZERO
    return money(sum(v * w for v, w in pairs) / sum(w for _, w in pairs))


def expected_receipt(item: Receivable, as_of: date, delay: int) -> tuple[date, Decimal]:
    """Expected collection date and probability-weighted amount for one invoice."""
    probability, fallback = COLLECTION_RULES[aging_bucket(item.due_date, as_of)]
    # Anything beyond two years is outside every horizon; capping it avoids date overflow.
    expected = min(item.due_date, as_of + timedelta(days=730)) + timedelta(days=delay)
    if expected <= as_of:
        expected = as_of + timedelta(days=fallback)
    return expected, money(item.balance * probability)


def compute_forecast(inputs: ForecastInputs, horizon_days: int) -> dict:
    """Project the daily cash balance. Pure function, deterministic."""
    receipts: dict[date, Decimal] = {}
    for item in inputs.receivables:
        if inputs.overdue_collected and item.due_date < inputs.as_of:
            when, amount = inputs.as_of + timedelta(days=OVERDUE_COLLECTED_AFTER), item.balance
        else:
            when, amount = expected_receipt(item, inputs.as_of, inputs.average_delay_days)
            when += timedelta(days=inputs.extra_delay_days)
        receipts[when] = receipts.get(when, ZERO) + amount

    daily_new = inputs.monthly_new_sales * inputs.collection_rate / DAYS_PER_MONTH
    daily_out = inputs.monthly_expenses / DAYS_PER_MONTH
    balance = low = high = inputs.opening_balance
    scheduled = new_sales = outflow = Decimal(0)
    series, milestones = [], {}
    shortage: date | None = None
    for offset in range(1, horizon_days + 1):
        day = inputs.as_of + timedelta(days=offset)
        booked = receipts.get(day, ZERO)
        fresh = daily_new if offset > inputs.collection_lag_days else Decimal(0)
        inflow = booked + fresh
        balance += inflow - daily_out
        low += inflow * Decimal("0.80") - daily_out * Decimal("1.10")
        high += inflow * Decimal("1.05") - daily_out * Decimal("0.95")
        scheduled, new_sales, outflow = scheduled + booked, new_sales + fresh, outflow + daily_out
        if shortage is None and balance < inputs.low_cash_threshold:
            shortage = day
        series.append(
            {
                "date": day,
                "inflow": money(inflow),
                "outflow": money(daily_out),
                "balance": money(balance),
                "low": money(low),
                "high": money(high),
            }
        )
        if offset in HORIZONS or offset == horizon_days:
            milestones[offset] = {
                "days": offset,
                "date": day,
                "scheduled_receivables": money(scheduled),
                "new_sales_collections": money(new_sales),
                "expected_inflow": money(scheduled + new_sales),
                "expected_outflow": money(outflow),
                "projected_balance": money(balance),
                "low": money(low),
                "high": money(high),
            }
    return {
        "as_of": inputs.as_of,
        "horizon_days": horizon_days,
        "opening_balance": money(inputs.opening_balance),
        "closing_balance": money(balance),
        "low_cash_threshold": money(inputs.low_cash_threshold),
        "shortage_date": shortage,
        "series": series,
        "milestones": list(milestones.values()),
    }


class ForecastService:
    """Collects historical inputs from the database and runs the forecast."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.analytics = AnalyticsService(ctx)

    def cash_position(self) -> Decimal:
        """Opening balance from settings plus all recorded cash movements to date."""
        ever = DateRange(date(1900, 1, 1), today())
        return (
            money(self.ctx.org_settings.opening_cash_balance)
            + self.analytics.received(ever)
            - self.analytics.spent(ever)
        )

    def _payment_behaviour(self) -> tuple[int, int, Decimal]:
        """Amount-weighted (delay after due date, lag after issue, collection rate)."""
        since = add_months(today(), -12)
        payments = PaymentRepository(self.ctx.db, self.ctx.org_id).completed(since, today())
        weight = sum((p.base_amount for p in payments), ZERO)
        delay, lag = 0, 30
        if weight:
            delay = round(sum((p.payment_date - p.invoice.due_date).days * p.base_amount for p in payments) / weight)
            lag = round(sum((p.payment_date - p.invoice.issue_date).days * p.base_amount for p in payments) / weight)
        repo = InvoiceRepository(self.ctx.db, self.ctx.org_id)
        mature, _ = repo.search(
            [*repo.filters(start=since), repo.model.due_date <= today() - timedelta(days=60)],
            page_size=None,
        )
        billed = [i for i in mature if i.is_open or i.payment_state == InvoiceStatus.PAID]
        total = sum((i.base_total for i in billed), ZERO)
        paid = sum((i.base_paid for i in billed), ZERO)
        rate = (paid / total).quantize(Decimal("0.001")) if total else Decimal("0.900")
        return min(max(delay, 0), 60), min(max(lag, 1), 120), rate

    def inputs(self) -> ForecastInputs:
        """Assemble inputs from the last three complete months and open invoices."""
        months = [DateRange(start, month_end(start)) for start in (add_months(today(), -n) for n in (1, 2, 3))]
        delay, lag, rate = self._payment_behaviour()
        repo = InvoiceRepository(self.ctx.db, self.ctx.org_id)
        return ForecastInputs(
            as_of=today(),
            opening_balance=self.cash_position(),
            receivables=[Receivable(i.invoice_number, i.due_date, i.base_balance) for i in repo.open_invoices()],
            average_delay_days=delay,
            collection_lag_days=lag,
            monthly_new_sales=weighted_average([self.analytics.invoiced(m) for m in months]),
            collection_rate=rate,
            monthly_expenses=weighted_average([self.analytics.spent(m) for m in months]),
            low_cash_threshold=money(self.ctx.org_settings.low_cash_threshold),
        )

    def forecast(self, horizon_days: int = 30) -> dict:
        """Forecast with assumptions and limitations spelled out."""
        self.ctx.require(Permission.REPORT_READ)
        inputs = self.inputs()
        fmt = self.ctx.format_money
        result = compute_forecast(inputs, horizon_days)
        result["currency_code"] = self.ctx.org_settings.currency_code
        result["assumptions"] = [
            f"Starting cash is {fmt(inputs.opening_balance)}: the opening balance in Settings plus all "
            "recorded payments minus all recorded expenses.",
            f"Open invoices are expected {inputs.average_delay_days} day(s) after their due date, the "
            "amount-weighted average delay of the last 12 months.",
            "Collection probabilities by age: "
            + ", ".join(f"{name} {int(p * 100)}%" for name, (p, _) in COLLECTION_RULES.items())
            + ".",
            f"New sales are estimated at {fmt(inputs.monthly_new_sales)} per month (weighted average of "
            f"three complete months), collected at {inputs.collection_rate * 100:.1f}% and only after "
            f"{inputs.collection_lag_days} days, so they never overlap with invoices already issued.",
            f"Expenses continue at {fmt(inputs.monthly_expenses)} per month (same weighted average).",
            "Low case: 20% less inflow, 10% more outflow. High case: 5% more inflow, 5% less outflow.",
        ]
        result["limitations"] = [
            "This is an estimate, not a guarantee. Actual cash depends on when customers pay.",
            "One-off costs, taxes, loans and seasonality are not modelled.",
            "Expenses are spread evenly over the month; real salary and rent dates cause short dips.",
        ]
        return result
