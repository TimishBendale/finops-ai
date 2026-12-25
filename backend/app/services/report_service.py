"""Builds report content. Rendering to PDF/Excel/CSV lives in ``export_service``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from backend.app.core.errors import BusinessRuleError
from backend.app.core.permissions import Permission
from backend.app.models.enums import InvoiceStatus, PaymentStatus
from backend.app.repositories import (
    CustomerRepository,
    ExpenseRepository,
    InvoiceRepository,
    PaymentRepository,
)
from backend.app.repositories.finance import BILLED_STATES, BankTransactionRepository
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.context import RequestContext
from backend.app.services.invoice_service import AGING_BUCKETS
from backend.app.utils.dates import DateRange, today, utcnow
from backend.app.utils.money import ZERO


class ReportType(StrEnum):
    """Reports available for download."""

    INVOICES = "invoices"
    PAYMENTS = "payments"
    OUTSTANDING = "outstanding"
    AGING = "aging"
    CUSTOMER_STATEMENT = "customer-statement"
    CASH_FLOW = "cash-flow"
    INCOME_EXPENSE = "income-expense"
    EXPENSES = "expenses"
    RECONCILIATION = "reconciliation"
    PERFORMANCE = "performance"


@dataclass
class Column:
    """A report column; ``kind`` drives formatting (text, money, int, date, percent)."""

    key: str
    label: str
    kind: str = "text"


@dataclass
class Report:
    """A rendered-format-independent report."""

    title: str
    organization: str
    currency: str
    columns: list[Column]
    rows: list[dict[str, Any]]
    summary: list[tuple[str, Any]] = field(default_factory=list)
    totals: dict[str, Any] = field(default_factory=dict)
    period: DateRange | None = None
    generated_at: datetime = field(default_factory=utcnow)
    note: str = ""

    @property
    def period_text(self) -> str:
        """Selected date range, or the as-of date for balance reports."""
        if self.period is None:
            return f"As of {today():%d %b %Y}"
        return f"{self.period.start:%d %b %Y} to {self.period.end:%d %b %Y}"

    def as_dict(self) -> dict:
        """JSON representation."""
        return {
            "title": self.title,
            "organization": self.organization,
            "currency": self.currency,
            "period": self.period_text,
            "generated_at": self.generated_at,
            "columns": [vars(c) for c in self.columns],
            "rows": self.rows,
            "totals": self.totals,
            "summary": [{"label": label, "value": value} for label, value in self.summary],
            "note": self.note,
        }


def _columns(*specs: tuple[str, ...]) -> list[Column]:
    return [Column(*spec) for spec in specs]


def _total(rows: list[dict], *keys: str) -> dict[str, Decimal]:
    return {key: sum((row[key] for row in rows), ZERO) for key in keys}


INVOICE_COLUMNS = _columns(
    ("invoice_number", "Invoice"),
    ("customer", "Customer"),
    ("issue_date", "Issued", "date"),
    ("due_date", "Due", "date"),
    ("status", "Status"),
    ("total", "Total", "money"),
    ("paid", "Paid", "money"),
    ("balance", "Balance", "money"),
)
PAYMENT_COLUMNS = _columns(
    ("date", "Date", "date"),
    ("reference", "Reference"),
    ("invoice_number", "Invoice"),
    ("customer", "Customer"),
    ("method", "Method"),
    ("status", "Status"),
    ("amount", "Amount", "money"),
)
EXPENSE_COLUMNS = _columns(
    ("date", "Date", "date"),
    ("category", "Category"),
    ("vendor", "Vendor"),
    ("description", "Description"),
    ("status", "Status"),
    ("amount", "Amount", "money"),
)


def invoice_row(invoice) -> dict:
    """Flatten an invoice for a table."""
    return {
        "invoice_number": invoice.invoice_number,
        "customer": invoice.customer_name,
        "issue_date": invoice.issue_date,
        "due_date": invoice.due_date,
        "status": invoice.status,
        "days_overdue": invoice.days_overdue,
        "currency": invoice.currency,
        "total": invoice.total_amount,
        "paid": invoice.amount_paid,
        "balance": invoice.balance,
        "base_total": invoice.base_total,
        "base_paid": invoice.base_paid,
        "base_balance": invoice.base_balance,
    }


def payment_row(payment) -> dict:
    """Flatten a payment for a table."""
    return {
        "date": payment.payment_date,
        "reference": payment.transaction_reference,
        "invoice_number": payment.invoice_number,
        "customer": payment.customer_name,
        "method": payment.payment_method,
        "status": payment.status,
        "currency": payment.currency,
        "amount": payment.amount,
        "base_amount": payment.base_amount,
    }


def expense_row(expense) -> dict:
    """Flatten an expense for a table."""
    return {
        "date": expense.expense_date,
        "category": expense.category,
        "vendor": expense.vendor,
        "description": expense.description,
        "status": expense.status,
        "currency": expense.currency,
        "amount": expense.amount,
        "base_amount": expense.base_amount,
    }


def in_currencies(base: str, columns: list[Column], rows: list[dict], counted: list[dict], *keys: str) -> dict:
    """Columns and totals for record lists.

    Amounts in different currencies cannot be added, so when any row is foreign
    the table gains a currency column plus base-currency columns, and only those
    are totalled.
    """
    if all(row["currency"] == base for row in rows):
        return {"columns": columns, "totals": _total(counted, *keys)}
    first = next(i for i, column in enumerate(columns) if column.kind == "money")
    labels = {column.key: column.label for column in columns}
    converted = [Column(f"base_{key}", f"{labels[key]} ({base})", "money") for key in keys]
    return {
        "columns": [*columns[:first], Column("currency", "Currency"), *columns[first:], *converted],
        "totals": _total(counted, *(f"base_{key}" for key in keys)),
    }


class ReportService:
    """Creates every report type from live data."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self.org = ctx.org_id
        self.analytics = AnalyticsService(ctx)

    def _report(self, title: str, columns: list[Column], rows: list[dict], **extra) -> Report:
        return Report(
            title=title,
            organization=self.ctx.user.organization.name,
            currency=self.ctx.org_settings.currency_code,
            columns=columns,
            rows=rows,
            **extra,
        )

    def build(self, kind: ReportType, rng: DateRange, customer_id: int | None = None) -> Report:
        """Dispatch to the builder for ``kind``."""
        self.ctx.require(Permission.REPORT_READ)
        if kind is ReportType.CUSTOMER_STATEMENT:
            if customer_id is None:
                raise BusinessRuleError("Select a customer for the statement.")
            return self.customer_statement(customer_id, rng)
        builders = {
            ReportType.INVOICES: self.invoices,
            ReportType.PAYMENTS: self.payments,
            ReportType.OUTSTANDING: self.outstanding,
            ReportType.AGING: self.aging,
            ReportType.CASH_FLOW: self.cash_flow,
            ReportType.INCOME_EXPENSE: self.income_expense,
            ReportType.EXPENSES: self.expenses,
            ReportType.RECONCILIATION: self.reconciliation,
            ReportType.PERFORMANCE: self.performance,
        }
        return builders[kind](rng)

    def invoices(self, rng: DateRange) -> Report:
        repo = InvoiceRepository(self.db, self.org)
        found, _ = repo.search(repo.filters(start=rng.start, end=rng.end), descending=False, page_size=None)
        billed = [invoice_row(i) for i in found if i.payment_state in BILLED_STATES]
        return self._report(
            "Invoice Summary",
            rows=[invoice_row(i) for i in found],
            **in_currencies(
                self.ctx.base_currency,
                INVOICE_COLUMNS,
                [invoice_row(i) for i in found],
                billed,
                "total",
                "paid",
                "balance",
            ),
            period=rng,
            note="Totals exclude draft and cancelled invoices.",
        )

    def payments(self, rng: DateRange) -> Report:
        repo = PaymentRepository(self.db, self.org)
        found, _ = repo.search(repo.filters(start=rng.start, end=rng.end), descending=False, page_size=None)
        valid = [payment_row(p) for p in found if p.status == PaymentStatus.COMPLETED]
        return self._report(
            "Payment History",
            rows=[payment_row(p) for p in found],
            **in_currencies(self.ctx.base_currency, PAYMENT_COLUMNS, [payment_row(p) for p in found], valid, "amount"),
            period=rng,
            note="Totals exclude voided payments.",
        )

    def outstanding(self, _rng: DateRange) -> Report:
        rows = self.analytics.customer_outstanding(limit=None)
        return self._report(
            "Outstanding Balances",
            _columns(
                ("customer", "Customer"),
                ("open_invoices", "Open invoices", "int"),
                ("outstanding", "Outstanding", "money"),
                ("overdue", "Of which overdue", "money"),
                ("max_days_overdue", "Oldest (days late)", "int"),
            ),
            rows,
            totals=_total(rows, "outstanding", "overdue"),
        )

    def aging(self, _rng: DateRange) -> Report:
        data = self.analytics.aging()
        columns = [
            Column("customer", "Customer"),
            *(Column(name, name, "money") for name in AGING_BUCKETS),
            Column("total", "Total", "money"),
        ]
        return self._report(
            "Accounts Receivable Aging",
            columns,
            data["customers"],
            totals=_total(data["customers"], *AGING_BUCKETS, "total"),
        )

    def customer_statement(self, customer_id: int, rng: DateRange) -> Report:
        """Chronological ledger with opening and running balance."""
        customer = CustomerRepository(self.db, self.org).get(customer_id)
        invoices = InvoiceRepository(self.db, self.org)
        payments = PaymentRepository(self.db, self.org)
        issued, _ = invoices.search(invoices.filters(customer_id=customer_id, end=rng.end), page_size=None)
        paid, _ = payments.search(
            payments.filters(customer_id=customer_id, status=PaymentStatus.COMPLETED.value, end=rng.end),
            page_size=None,
        )
        entries = [
            (i.issue_date, 0, "Invoice", i.invoice_number, i.base_total, ZERO)
            for i in issued
            if i.payment_state in BILLED_STATES
        ] + [
            (p.payment_date, 1, "Payment", p.transaction_reference, ZERO, p.base_amount - p.exchange_difference)
            for p in paid
        ]
        balance = opening = ZERO
        rows = []
        for when, _, kind, reference, charge, credit in sorted(entries, key=lambda e: (e[0], e[1], e[3])):
            balance += charge - credit
            if when < rng.start:
                opening = balance
                continue
            rows.append(
                {
                    "date": when,
                    "type": kind,
                    "reference": reference,
                    "charge": charge,
                    "credit": credit,
                    "balance": balance,
                }
            )
        return self._report(
            f"Customer Statement - {customer.company_name}",
            _columns(
                ("date", "Date", "date"),
                ("type", "Type"),
                ("reference", "Reference"),
                ("charge", "Charges", "money"),
                ("credit", "Payments", "money"),
                ("balance", "Balance", "money"),
            ),
            rows,
            totals=_total(rows, "charge", "credit"),
            summary=[("Opening balance", opening), ("Closing balance", balance)],
            period=rng,
        )

    def cash_flow(self, rng: DateRange) -> Report:
        rows = self.analytics.monthly_cash_flow(rng)
        return self._report(
            "Monthly Cash Flow",
            _columns(
                ("month", "Month"),
                ("inflow", "Cash in", "money"),
                ("outflow", "Cash out", "money"),
                ("net", "Net cash flow", "money"),
            ),
            rows,
            totals=_total(rows, "inflow", "outflow", "net"),
            period=rng,
        )

    def income_expense(self, rng: DateRange) -> Report:
        """Invoiced income (accrual) against expenses, per month."""
        rows = [
            {
                "month": r["month"],
                "income": r["invoiced"],
                "expenses": r["outflow"],
                "result": r["invoiced"] - r["outflow"],
            }
            for r in self.analytics.monthly_cash_flow(rng)
        ]
        return self._report(
            "Income and Expense Summary",
            _columns(
                ("month", "Month"),
                ("income", "Invoiced income", "money"),
                ("expenses", "Expenses", "money"),
                ("result", "Result", "money"),
            ),
            rows,
            totals=_total(rows, "income", "expenses", "result"),
            period=rng,
            note="Income is recognised when invoiced, including tax.",
        )

    def expenses(self, rng: DateRange) -> Report:
        found = ExpenseRepository(self.db, self.org).in_range(*rng)
        rows = [expense_row(e) for e in found]
        return self._report(
            "Expense Category Report",
            rows=sorted(rows, key=lambda r: (r["category"], r["date"])),
            **in_currencies(self.ctx.base_currency, EXPENSE_COLUMNS, rows, rows, "amount"),
            summary=[(r["category"], r["amount"]) for r in self.analytics.expenses_by_category(rng)],
            period=rng,
        )

    def reconciliation(self, rng: DateRange) -> Report:
        self.ctx.require(Permission.RECONCILIATION_READ)
        repo = BankTransactionRepository(self.db, self.org)
        model = repo.model
        found, _ = repo.search([model.transaction_date >= rng.start, model.transaction_date <= rng.end], page_size=None)
        rows = [
            {
                "date": t.transaction_date,
                "external_id": t.external_id,
                "type": t.transaction_type,
                "customer": t.customer_name,
                "reference": t.reference_number,
                "status": t.status,
                "currency": t.currency,
                "amount": t.amount,
            }
            for t in sorted(found, key=lambda t: t.transaction_date)
        ]
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        foreign = any(row["currency"] != self.ctx.base_currency for row in rows)
        return self._report(
            "Reconciliation Summary",
            _columns(
                ("date", "Date", "date"),
                ("external_id", "Transaction"),
                ("type", "Type"),
                ("customer", "Party"),
                ("reference", "Reference"),
                ("status", "Status"),
                *([("currency", "Currency")] if foreign else []),
                ("amount", "Amount", "money"),
            ),
            rows,
            summary=sorted(counts.items()),
            period=rng,
        )

    def performance(self, rng: DateRange) -> Report:
        """KPIs for the range next to the preceding range."""
        data = self.analytics.summary(rng)
        previous = data["previous"]
        labels = (
            ("total_invoiced", "Total invoiced"),
            ("total_received", "Payments received"),
            ("total_expenses", "Expenses"),
            ("net_cash_flow", "Net cash flow"),
        )
        rows = [
            {"metric": label, "current": data[key], "previous": previous[key], "change": data[key] - previous[key]}
            for key, label in labels
        ]
        gap = [] if previous["is_comparable"] else [("Preceding period", "Incomplete records; not comparable")]
        return self._report(
            "Financial Performance Summary",
            _columns(
                ("metric", "Metric"),
                ("current", "Selected period", "money"),
                ("previous", "Preceding period", "money"),
                ("change", "Change", "money"),
            ),
            rows,
            summary=[
                ("Outstanding balance (today)", data["outstanding_balance"]),
                ("Overdue amount (today)", data["overdue_amount"]),
                ("Collection rate", f"{data['collection_rate']}%"),
                ("Active customers", data["active_customers"]),
                *(
                    (f"Top customer {i}: {row['customer']}", row["invoiced"])
                    for i, row in enumerate(self.analytics.top_customers(rng), start=1)
                ),
                *gap,
            ],
            period=rng,
        )


def customer_report(ctx: RequestContext, customers: list) -> Report:
    """Customer list export."""
    return Report(
        title="Customers",
        organization=ctx.user.organization.name,
        currency=ctx.org_settings.currency_code,
        columns=_columns(
            ("company_name", "Company"),
            ("customer_name", "Contact"),
            ("email", "Email"),
            ("phone", "Phone"),
            ("city", "City"),
            ("state", "State"),
            ("country", "Country"),
            ("payment_terms_days", "Terms (days)", "int"),
            ("credit_limit", "Credit limit", "money"),
            ("status", "Status"),
            ("outstanding_balance", "Outstanding", "money"),
            ("overdue_balance", "Overdue", "money"),
        ),
        rows=[c.model_dump() for c in customers],
    )


def list_report(ctx: RequestContext, title: str, kind: str, records: list) -> Report:
    """Export of a filtered invoice, payment or expense list."""
    columns, flatten, key = {
        "invoices": (INVOICE_COLUMNS, invoice_row, "total"),
        "payments": (PAYMENT_COLUMNS, payment_row, "amount"),
        "expenses": (EXPENSE_COLUMNS, expense_row, "amount"),
    }[kind]
    rows = [flatten(r) for r in records]
    counted = [
        r for r in rows if r.get("status") not in (InvoiceStatus.DRAFT, InvoiceStatus.CANCELLED, PaymentStatus.VOIDED)
    ]
    return Report(
        title=title,
        organization=ctx.user.organization.name,
        currency=ctx.base_currency,
        rows=rows,
        **in_currencies(ctx.base_currency, columns, rows, counted, key),
    )


def file_stem(report: Report, when: date | None = None) -> str:
    """Safe file name without extension."""
    words = "".join(c if c.isascii() and c.isalnum() else "-" for c in report.title.lower())
    return "-".join(filter(None, words.split("-"))) + f"-{when or today():%Y%m%d}"
