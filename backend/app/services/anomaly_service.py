"""Transparent, rule-based anomaly detection.

Outliers use the robust z-score 0.6745 * (x - median) / MAD, which one extreme
value cannot distort the way it distorts a mean and standard deviation.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from itertools import pairwise
from statistics import median

from sqlalchemy import func, select

from backend.app.core.permissions import Permission
from backend.app.models import Expense, Invoice, InvoiceItem, Payment
from backend.app.models.enums import PaymentStatus
from backend.app.repositories import ExpenseRepository, PaymentRepository
from backend.app.services.context import RequestContext
from backend.app.utils.dates import add_months, today
from backend.app.utils.money import money

Z_LIMIT = 3.5
MIN_SAMPLE = 6
DUPLICATE_WINDOW_DAYS = 5
DISCLAIMER = "Flags are statistical indicators for human review, not proof of error or fraud."


def robust_outliers(values: list[Decimal]) -> dict[int, float]:
    """Indexes of unusually *high* values mapped to their robust z-score."""
    if len(values) < MIN_SAMPLE:
        return {}
    numbers = [float(v) for v in values]
    centre = median(numbers)
    mad = median(abs(n - centre) for n in numbers)
    # With (nearly) constant data MAD is ~0; a 5% floor avoids flagging trivial changes.
    mad = max(mad, abs(centre) * 0.05)
    if mad == 0:
        return {}
    scores = {i: 0.6745 * (n - centre) / mad for i, n in enumerate(numbers)}
    return {i: round(z, 1) for i, z in scores.items() if z > Z_LIMIT}


class AnomalyService:
    """Flags records that deserve a second look."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.since = add_months(today(), -12)

    def duplicate_payments(self) -> list[dict]:
        """Payments by one customer with equal amounts within a few days."""
        self.ctx.require(Permission.PAYMENT_READ)
        groups: dict[tuple, list[Payment]] = defaultdict(list)
        for payment in PaymentRepository(self.ctx.db, self.ctx.org_id).completed(self.since):
            groups[(payment.customer_id, payment.currency, payment.amount)].append(payment)
        flags = []
        for payments in groups.values():
            for first, second in pairwise(payments):
                gap = (second.payment_date - first.payment_date).days
                if gap <= DUPLICATE_WINDOW_DAYS:
                    same = first.invoice_id == second.invoice_id
                    target = "the same invoice" if same else "different invoices"
                    flags.append(
                        {
                            "type": "Possible duplicate payment",
                            "severity": "High" if same else "Medium",
                            "record": f"{first.transaction_reference} / {second.transaction_reference}",
                            "party": second.customer_name,
                            "date": second.payment_date,
                            "amount": second.base_amount,
                            "reason": f"Two payments of {self.ctx.format_money(second.amount, second.currency)} on "
                            f"{target}, {gap} day(s) apart, with different references.",
                        }
                    )
        return flags

    def duplicate_expenses(self) -> list[dict]:
        """Same vendor, category and amount within a few days."""
        self.ctx.require(Permission.EXPENSE_READ)
        groups: dict[tuple, list[Expense]] = defaultdict(list)
        for expense in ExpenseRepository(self.ctx.db, self.ctx.org_id).in_range(self.since):
            groups[(expense.vendor.lower(), expense.category, expense.currency, expense.amount)].append(expense)
        return [
            {
                "type": "Possible duplicate expense",
                "severity": "Medium",
                "record": f"Expense #{first.id} / #{second.id}",
                "party": second.vendor,
                "date": second.expense_date,
                "amount": second.base_amount,
                "reason": f"Two identical expenses {(second.expense_date - first.expense_date).days} day(s) apart.",
            }
            for expenses in groups.values()
            for first, second in pairwise(expenses)
            if (second.expense_date - first.expense_date).days <= DUPLICATE_WINDOW_DAYS
        ]

    def large_payments(self) -> list[dict]:
        """Payments far above the organization's typical payment."""
        self.ctx.require(Permission.PAYMENT_READ)
        payments = PaymentRepository(self.ctx.db, self.ctx.org_id).completed(self.since)
        amounts = [p.base_amount for p in payments]
        typical = median(amounts) if amounts else 0
        return [
            {
                "type": "Unusually large payment",
                "severity": "Medium",
                "record": payments[i].transaction_reference,
                "party": payments[i].customer_name,
                "date": payments[i].payment_date,
                "amount": payments[i].base_amount,
                "reason": f"Robust z-score {z}; the median payment is {self.ctx.format_money(typical)}.",
            }
            for i, z in robust_outliers(amounts).items()
        ]

    def high_expenses(self) -> list[dict]:
        """Expenses far above what is normal for their category."""
        self.ctx.require(Permission.EXPENSE_READ)
        groups: dict[str, list[Expense]] = defaultdict(list)
        for expense in ExpenseRepository(self.ctx.db, self.ctx.org_id).in_range(self.since):
            groups[expense.category].append(expense)
        flags = []
        for category, expenses in groups.items():
            amounts = [e.base_amount for e in expenses]
            for i, z in robust_outliers(amounts).items():
                flags.append(
                    {
                        "type": "Unusually high expense",
                        "severity": "Medium",
                        "record": f"Expense #{expenses[i].id}",
                        "party": expenses[i].vendor,
                        "date": expenses[i].expense_date,
                        "amount": expenses[i].base_amount,
                        "reason": f"Robust z-score {z} within {category}; the category median is "
                        f"{self.ctx.format_money(median(amounts))}.",
                    }
                )
        return flags

    def inconsistent_records(self) -> list[dict]:
        """Invoices whose totals disagree with their items or payments."""
        self.ctx.require(Permission.INVOICE_READ)
        db, org = self.ctx.db, self.ctx.org_id
        paid = {
            key: money(value)
            for key, value in db.execute(
                select(Payment.invoice_id, func.sum(Payment.amount))
                .where(Payment.organization_id == org, Payment.status == PaymentStatus.COMPLETED.value)
                .group_by(Payment.invoice_id)
            )
        }
        lines = {
            key: money(value)
            for key, value in db.execute(
                select(InvoiceItem.invoice_id, func.sum(InvoiceItem.line_total))
                .join(Invoice, Invoice.id == InvoiceItem.invoice_id)
                .where(Invoice.organization_id == org)
                .group_by(InvoiceItem.invoice_id)
            )
        }
        early = set(
            db.scalars(
                select(Payment.invoice_id)
                .join(Invoice, Invoice.id == Payment.invoice_id)
                .where(
                    Payment.organization_id == org,
                    Payment.status == PaymentStatus.COMPLETED.value,
                    Payment.payment_date < Invoice.issue_date,
                )
            )
        )
        flags = []
        for invoice in db.scalars(select(Invoice).where(Invoice.organization_id == org)):
            problems = []
            recorded = paid.get(invoice.id, money(0))
            if recorded != invoice.amount_paid:
                problems.append(
                    f"amount paid is {self.ctx.format_money(invoice.amount_paid, invoice.currency)} "
                    "but payments add up to "
                    f"{self.ctx.format_money(recorded, invoice.currency)}"
                )
            if lines.get(invoice.id, money(0)) != invoice.subtotal:
                problems.append("line items do not add up to the subtotal")
            if invoice.subtotal - invoice.discount + invoice.tax_amount != invoice.total_amount:
                problems.append("subtotal, discount and tax do not add up to the total")
            if invoice.id in early:
                problems.append("a payment is dated before the invoice was issued")
            if problems:
                flags.append(
                    {
                        "type": "Inconsistent record",
                        "severity": "High",
                        "record": invoice.invoice_number,
                        "party": invoice.customer_name,
                        "date": invoice.issue_date,
                        "amount": invoice.base_total,
                        "reason": "; ".join(problems).capitalize() + ".",
                    }
                )
        return flags

    def detect_all(self) -> dict:
        """Run every rule."""
        flags = (
            self.duplicate_payments()
            + self.inconsistent_records()
            + self.large_payments()
            + self.high_expenses()
            + self.duplicate_expenses()
        )
        flags.sort(key=lambda f: (f["severity"] != "High", -f["amount"]))
        return {"count": len(flags), "flags": flags, "disclaimer": DISCLAIMER}
