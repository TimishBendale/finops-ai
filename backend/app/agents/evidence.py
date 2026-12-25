"""Shows where the figures of an answer come from: records, method and references."""

from __future__ import annotations

from typing import Any

from backend.app.agents.state import ToolResult

# tool -> (records it reads, how the figure is calculated)
SOURCES: dict[str, tuple[str, str]] = {
    "get_all_invoices": ("Invoices", "Balance = total minus amount paid, in the base currency."),
    "get_invoice_by_id": ("Invoice, its items and payments", "Balance = total minus amount paid."),
    "get_overdue_invoices": ("Open invoices", "Overdue = still open after the due date; days are counted from it."),
    "get_customer_balance": ("Open invoices by customer", "Sum of total minus amount paid per customer."),
    "get_customer_payment_history": ("Payments of the customer", "Listed as recorded, voided payments included."),
    "get_total_outstanding": ("Open invoices", "Sum of total minus amount paid; drafts and cancelled are excluded."),
    "get_recent_payments": ("Completed payments", "Sum by payment date; voided payments are excluded."),
    "get_expense_summary": ("Expenses", "Sum by expense date and category."),
    "get_expense_changes": ("Expenses", "Last complete month against the average of the three months before it."),
    "calculate_net_cash_flow": ("Completed payments and expenses", "Net cash flow = payments received minus expenses."),
    "forecast_cash_flow": (
        "Open invoices, payments, expenses and sales history",
        "Cash today + expected receipts - average expenses, day by day.",
    ),
    "simulate_scenario": (
        "The same records as the cash flow forecast",
        "Forecast with your changes minus the current forecast. Nothing is saved.",
    ),
    "reconcile_transactions": (
        "Bank transactions, open invoices, payments and expenses",
        "Confidence adds points for reference (45), amount (30), name (15) and date (10).",
    ),
    "detect_duplicate_payments": (
        "Completed payments of the last 12 months",
        "Same customer, currency and amount within five days.",
    ),
    "detect_anomalies": (
        "Payments, invoices and expenses of the last 12 months",
        "Fixed rules, and a robust z-score above 3.5 for unusually large amounts.",
    ),
    "generate_payment_reminder": ("Overdue invoices of the customer", "Balances per invoice currency."),
    "generate_financial_report": ("The records of the selected report", "Same calculation as on the Reports page."),
    "get_dashboard_metrics": ("Invoices, payments and expenses", "Same calculation as on the Dashboard."),
    "compare_periods": ("Invoices, payments and expenses", "This month to date against the same days last month."),
    "prioritize_collections": (
        "Overdue invoices and earlier payments",
        "Points for amount (40), days overdue (35) and payment history (25).",
    ),
    "get_payment_behaviour": (
        "Fully paid invoices and their completed payments",
        "Delay = last payment date minus due date.",
    ),
    "get_financial_health": (
        "Invoices, payments and expenses",
        "Weighted average of five factors; the weights are set in Settings.",
    ),
}
_REFERENCE_KEYS = ("invoice_number", "reference", "transaction")
MAX_REFERENCES = 8


def record_count(data: Any) -> int | None:
    """How many records a tool result describes, when it says so."""
    if not isinstance(data, dict):
        return None
    for key in ("count", "row_count", "open_invoices"):
        if isinstance(data.get(key), int):
            return data[key]
    lists = [len(v) for v in data.values() if isinstance(v, list)]
    return max(lists) if lists else None


def _references(value: Any, found: dict[str, None]) -> None:
    if isinstance(value, dict):
        for key in _REFERENCE_KEYS:
            if isinstance(value.get(key), str) and value[key]:
                found[value[key]] = None
        value = list(value.values())
    if isinstance(value, list):
        for child in value:
            _references(child, found)


def _period(data: dict) -> str | None:
    start, end = data.get("start") or data.get("start_date"), data.get("end") or data.get("end_date")
    return f"{start} to {end}" if start and end else None


def collect(results: list[ToolResult]) -> list[dict[str, Any]]:
    """One evidence entry per successful tool call."""
    entries = []
    for result in results:
        if result["error"] is not None:
            continue
        data, found = result["data"], {}
        _references(data, found)
        source, method = SOURCES[result["name"]]
        entries.append(
            {
                "tool": result["name"],
                "source": source,
                "calculation": method,
                "period": _period(data),
                "records": record_count(data),
                "references": list(found)[:MAX_REFERENCES],
                "more_references": max(len(found) - MAX_REFERENCES, 0),
            }
        )
    return entries
