"""Customer payment behaviour and explainable collection priorities."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from statistics import mean, pstdev

from backend.app.core.errors import BusinessRuleError
from backend.app.core.permissions import Permission
from backend.app.models import Invoice, Payment
from backend.app.models.enums import InvoiceStatus
from backend.app.repositories import CustomerRepository, InvoiceRepository, PaymentRepository
from backend.app.services.context import RequestContext
from backend.app.services.invoice_service import InvoiceService
from backend.app.utils.dates import today
from backend.app.utils.money import ZERO
from backend.app.utils.text import clean_text

# A pattern needs at least this many fully paid invoices.
MIN_HISTORY = 3
# Points available per reason; together 100.
POINTS_AMOUNT, POINTS_AGE, POINTS_HISTORY = 40, 35, 25
FULL_AGE_DAYS = 90
HIGH_AT, MEDIUM_AT = 60, 35
METHOD = (
    f"Up to {POINTS_AMOUNT} points for the balance compared with your largest overdue balance, up to "
    f"{POINTS_AGE} for days overdue (full points at {FULL_AGE_DAYS} days) and up to {POINTS_HISTORY} for how "
    f"often the customer paid late before. Customers with fewer than {MIN_HISTORY} fully paid invoices get "
    "half of the history points."
)


@dataclass
class Behaviour:
    """How one customer has paid so far. A delay is negative when paid early."""

    customer_id: int
    customer: str
    delays: list[int] = field(default_factory=list)  # oldest settlement first
    last_payment: date | None = None

    @property
    def late_share(self) -> float | None:
        """Share of settled invoices paid after the due date, once a pattern exists."""
        if len(self.delays) < MIN_HISTORY:
            return None
        return sum(d > 0 for d in self.delays) / len(self.delays)

    @property
    def pattern(self) -> str:
        """Plain-language classification."""
        share = self.late_share
        if share is None:
            return "Not enough history"
        if share >= 0.6:
            return "Consistently late"
        return "Sometimes late" if share > 0.2 else "Reliable"

    @property
    def trend(self) -> str:
        """The latest three settlements against the earlier ones."""
        recent, earlier = self.delays[-3:], self.delays[:-3]
        if len(earlier) < MIN_HISTORY:
            return "Not enough history"
        change = mean(recent) - mean(earlier)
        if abs(change) < 3:
            return "Stable"
        return "Getting slower" if change > 0 else "Getting faster"

    def as_dict(self) -> dict:
        """Row for tables; percentages and averages stay empty without data."""
        paid = len(self.delays)
        on_time = sum(d <= 0 for d in self.delays)
        return {
            "customer_id": self.customer_id,
            "customer": self.customer,
            "settled_invoices": paid,
            "on_time_pct": round(on_time / paid * 100, 1) if paid else None,
            "average_delay_days": round(mean(self.delays), 1) if paid else None,
            "variation_days": round(pstdev(self.delays), 1) if paid > 1 else None,
            "pattern": self.pattern,
            "trend": self.trend,
            "last_payment": self.last_payment,
        }


def priority_score(balance: Decimal, largest: Decimal, days: int, late_share: float | None) -> tuple[int, list[str]]:
    """Score from 0 to 100 with the points behind it. Pure and deterministic."""
    amount = round(POINTS_AMOUNT * float(balance / largest)) if largest else 0
    age = round(POINTS_AGE * min(days, FULL_AGE_DAYS) / FULL_AGE_DAYS)
    history = round(POINTS_HISTORY * (0.5 if late_share is None else late_share))
    if late_share is None:
        habit = "too little payment history to judge"
    else:
        habit = f"{late_share:.0%} of earlier invoices were paid late"
    return amount + age + history, [
        f"Balance: {amount} of {POINTS_AMOUNT} points",
        f"{days} days overdue: {age} of {POINTS_AGE} points",
        f"History: {history} of {POINTS_HISTORY} points ({habit})",
    ]


def priority_level(score: int) -> str:
    """Name of a score range."""
    return "High" if score >= HIGH_AT else "Medium" if score >= MEDIUM_AT else "Low"


ACTIONS = {
    "High": "Call the customer and agree on a payment date",
    "Medium": "Send a firm reminder",
    "Low": "Send a friendly reminder",
}


class CollectionsService:
    """Read-only analysis; it never contacts a customer."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx

    def _behaviours(self) -> dict[int, Behaviour]:
        """Behaviour per customer from fully paid invoices and their completed payments."""
        result: dict[int, Behaviour] = {}
        by_invoice: dict[int, list[Payment]] = defaultdict(list)
        for payment in PaymentRepository(self.ctx.db, self.ctx.org_id).completed():
            by_invoice[payment.invoice_id].append(payment)
            entry = result.setdefault(payment.customer_id, Behaviour(payment.customer_id, payment.customer_name))
            entry.last_payment = max(filter(None, (entry.last_payment, payment.payment_date)))
        settled: list[tuple[date, Invoice]] = []
        for payments in by_invoice.values():
            invoice = payments[0].invoice
            if invoice.payment_state == InvoiceStatus.PAID:
                settled.append((max(p.payment_date for p in payments), invoice))
        for paid_on, invoice in sorted(settled, key=lambda pair: (pair[0], pair[1].id)):
            result[invoice.customer_id].delays.append((paid_on - invoice.due_date).days)
        return result

    def behaviour(self, customer_id: int | None = None) -> dict:
        """Payment behaviour of every paying customer, slowest first."""
        self.ctx.require(Permission.PAYMENT_READ)
        known = self._behaviours().values()
        rows = [b.as_dict() for b in known if customer_id in (None, b.customer_id)]
        rows.sort(key=lambda r: (r["average_delay_days"] is not None, r["average_delay_days"]), reverse=True)
        return {
            "count": len(rows),
            "consistently_late": sum(r["pattern"] == "Consistently late" for r in rows),
            "minimum_history": MIN_HISTORY,
            "customers": rows,
        }

    def priorities(self, limit: int | None = None) -> dict:
        """Overdue invoices in the order they should be chased."""
        self.ctx.require(Permission.INVOICE_READ)
        overdue = [i for i in InvoiceRepository(self.ctx.db, self.ctx.org_id).open_invoices() if i.days_overdue]
        behaviours = self._behaviours() if overdue else {}
        largest = max((i.base_balance for i in overdue), default=ZERO)
        rows = []
        for invoice in overdue:
            known = behaviours.get(invoice.customer_id)
            score, reasons = priority_score(
                invoice.base_balance, largest, invoice.days_overdue, known.late_share if known else None
            )
            level = priority_level(score)
            rows.append(
                {
                    "invoice_id": invoice.id,
                    "invoice_number": invoice.invoice_number,
                    "customer_id": invoice.customer_id,
                    "customer": invoice.customer_name,
                    "due_date": invoice.due_date,
                    "days_overdue": invoice.days_overdue,
                    "balance": invoice.base_balance,
                    "score": score,
                    "priority": level,
                    "reasons": reasons,
                    "suggested_action": ACTIONS[level],
                }
            )
        rows.sort(key=lambda r: (-r["score"], -r["balance"], r["invoice_id"]))
        return {
            "as_of": today(),
            "count": len(rows),
            "total_overdue": sum((r["balance"] for r in rows), ZERO),
            "method": METHOD,
            "invoices": rows[:limit],
        }

    def reminder_for(self, customer_id: int) -> dict:
        """Reminder draft for everything one customer owes and is late with."""
        self.ctx.require(Permission.INVOICE_READ)
        customer = CustomerRepository(self.ctx.db, self.ctx.org_id).get(customer_id)
        overdue = InvoiceService(self.ctx).overdue(customer_id=customer.id)
        if not overdue:
            raise BusinessRuleError(f"{customer.company_name} has no overdue invoices.")
        return self.reminder(overdue)

    def reminder(self, invoices: list[Invoice]) -> dict:
        """Draft text for overdue invoices of one customer. Nothing is sent."""
        customer, fmt = invoices[0].customer, self.ctx.format_money
        total = sum((i.base_balance for i in invoices), ZERO)
        # The customer is asked for what was invoiced, so each currency is totalled on its own.
        by_currency: dict[str, object] = {}
        for i in invoices:
            by_currency[i.currency] = by_currency.get(i.currency, ZERO) + i.balance
        owed = " and ".join(fmt(value, code) for code, value in sorted(by_currency.items()))
        oldest = max(i.days_overdue for i in invoices)
        if oldest > 60:
            tone = "Final reminder"
            ask = "Please arrange payment within 5 business days, or contact us today to agree on a plan."
        elif oldest > 30:
            tone = "Second reminder"
            ask = "Please arrange payment within 7 days or let us know if something is holding it up."
        else:
            tone = "Friendly reminder"
            ask = "If you have already paid, please ignore this message. Otherwise, please pay soon."
        lines = [
            f"- {i.invoice_number}: {fmt(i.balance, i.currency)}, due {i.due_date:%d %b %Y} "
            f"({i.days_overdue} days overdue)"
            for i in invoices
        ]
        body = "\n".join(
            [
                f"Dear {clean_text(customer.customer_name, 150)},",
                "",
                f"Our records show an overdue balance of {owed} for {clean_text(customer.company_name, 200)}:",
                "",
                *lines,
                "",
                ask,
                "",
                "Kind regards,",
                f"{self.ctx.user.organization.name} - Accounts Receivable",
            ]
        )
        return {
            "customer": customer.company_name,
            "amount": total,
            "invoices": len(invoices),
            "oldest_days": oldest,
            "subject": f"{tone}: overdue balance of {owed}",
            "body": body,
        }
