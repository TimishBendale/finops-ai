"""Agent 5: financial reporting."""

from __future__ import annotations

from backend.app.agents.base import Rendered, SpecialistAgent, call, chart, day, span, table
from backend.app.agents.overdue import INVOICE_COLUMNS, OverdueAgent

PAYMENT_COLUMNS = {
    "date": "Date",
    "customer": "Customer",
    "invoice_number": "Invoice",
    "method": "Method",
    "reference": "Reference",
    "amount": "Amount",
}


class ReportingAgent(SpecialistAgent):
    """Answers questions about balances, collections, expenses and KPIs."""

    name = "reporting_agent"
    title = "Financial reporting"
    description = (
        "outstanding totals, collections, expenses by category, top customers, period comparisons, "
        "invoice or customer look-ups, the financial health score, and complete financial summaries"
    )
    prompt = (
        "You are the financial reporting agent. Answer with exact figures from tools, explain KPIs in plain "
        "language and state the period covered."
    )
    tools = (
        "get_total_outstanding",
        "get_recent_payments",
        "get_expense_summary",
        "get_dashboard_metrics",
        "compare_periods",
        "generate_financial_report",
        "get_all_invoices",
        "get_invoice_by_id",
        "get_customer_balance",
        "get_customer_payment_history",
        "get_financial_health",
    )

    def plan(self, intents, params):
        period = params.get("period_args") or {}
        recent = {"period": "last_12_months"}  # a question without a period; the answer states the dates
        calls = []
        if "invoice_lookup" in intents:
            calls += [call("get_invoice_by_id", invoice=n) for n in params["invoice_numbers"][:5]]
        if "customer_lookup" in intents:
            calls.append(call("get_customer_balance", customer=params["customer"]))
            calls.append(call("get_customer_payment_history", customer=params["customer"], limit=10))
        if "outstanding_total" in intents:
            calls.append(call("get_total_outstanding"))
        if "collections" in intents:
            calls.append(call("get_recent_payments", **(period or recent)))
        if "partially_paid" in intents:
            calls.append(call("get_all_invoices", partially_paid=True, limit=100))
        if "expenses" in intents:
            args = {"category": params["category"]} if "category" in params else {}
            calls.append(call("get_expense_summary", **(period or recent), **args))
        if "open_invoices" in intents:
            args = {"above": params["above"]} if "above" in params else {}
            calls.append(call("get_all_invoices", open_only=True, limit=100, **args))
        if "invoices_by_status" in intents:
            calls.append(call("get_all_invoices", status=params["status"], limit=100))
        if "due_soon" in intents:
            days = params.get("due_within", params.get("horizon_days", 7))
            calls.append(call("get_all_invoices", due_within_days=days, limit=100))
        if "comparison" in intents:
            calls.append(call("compare_periods"))
        if "top_customers" in intents:
            args = period or {"period": "last_12_months"}
            calls.append(
                call("generate_financial_report", report_type="top-customers", limit=params.get("top_n") or 5, **args)
            )
        if "health_score" in intents:
            calls.append(call("get_financial_health"))
        if "summary" in intents:
            args = period or {"period": "last_30_days"}
            calls.append(call("get_dashboard_metrics", **args))
            calls.append(
                call("generate_financial_report", report_type="top-customers", limit=5, period="last_12_months")
            )
        return calls

    def render(self, tool, data, money):
        handler = {
            "get_total_outstanding": self._outstanding,
            "get_recent_payments": self._collections,
            "get_expense_summary": self._expenses,
            "get_dashboard_metrics": self._metrics,
            "compare_periods": self._comparison,
            "generate_financial_report": self._report,
            "get_all_invoices": self._invoices,
            "get_invoice_by_id": self._invoice,
            "get_customer_balance": self._customer,
            "get_customer_payment_history": self._payments,
            "get_financial_health": self._health,
        }.get(tool)
        return handler(data, money) if handler else Rendered("")

    @staticmethod
    def _outstanding(data, money):
        return Rendered(
            f"Your total outstanding balance is **{money(data['outstanding'])}** across "
            f"{data['open_invoices']} open invoices. Of that, {money(data['overdue'])} "
            f"({data['overdue_invoices']} invoices) is overdue."
        )

    @staticmethod
    def _collections(data, money):
        return Rendered(
            f"You collected **{money(data['total_received'])}** in {data['count']} payment(s) from {span(data)}.",
            [table("Latest payments in this period", data["payments"], PAYMENT_COLUMNS, ["amount"])],
            downloads=[{"label": "Payment history", "report_type": "payments"}],
        )

    @staticmethod
    def _expenses(data, money):
        subject = f"{data['category']} expenses" if data["category"] else "Expenses"
        text = f"{subject} from {span(data)} were **{money(data['total_expenses'])}** ({data['count']} records)."
        if data["categories"] and not data["category"]:
            top = data["categories"][0]
            text += f" The largest category was {top['category']} at {money(top['amount'])}."
        columns = {"category": "Category", "count": "Records", "amount": "Amount"}
        return Rendered(
            text,
            [table("Expenses by category", data["categories"], columns, ["amount"])],
            [chart("bar_h", "Expenses by category", data["categories"], "category", {"amount": "Amount"})],
        )

    @staticmethod
    def _metrics(data, money):
        previous = data["previous"]
        period = f"{day(data['start_date'])} to {day(data['end_date'])}"
        text = (
            f"**Financial summary for {period}**\n\n"
            f"- Invoiced: {money(data['total_invoiced'])} (preceding period {money(previous['total_invoiced'])})\n"
            f"- Payments received: {money(data['total_received'])} "
            f"(preceding period {money(previous['total_received'])})\n"
            f"- Expenses: {money(data['total_expenses'])} (preceding period {money(previous['total_expenses'])})\n"
            f"- Net cash flow: {money(data['net_cash_flow'])}\n"
            f"- Collection rate: {data['collection_rate']}% of the amount invoiced in this period\n"
            f"- Outstanding today: {money(data['outstanding_balance'])} on {data['open_invoices']} invoices\n"
            f"- Overdue today: {money(data['overdue_amount'])} on {data['overdue_invoices']} invoices\n"
            f"- Active customers: {data['active_customers']}"
        )
        if not previous["is_comparable"]:
            text += "\n\nRecords do not cover the whole preceding period, so those figures are not comparable."
        return Rendered(text, downloads=[{"label": "Performance summary", "report_type": "performance"}])

    @staticmethod
    def _health(data, money):
        if data["score"] is None:
            return Rendered("There is not enough data for a financial health score yet.")
        rows = [f for f in data["factors"] if f["score"] is not None]
        text = f"Your financial health score is **{data['score']} of 100 ({data['grade']})**.\n\n" + "\n".join(
            f"- {f['label']}: {f['score']} of 100. {f['evidence']}." for f in rows
        )
        if data["suggestions"]:
            text += "\n\nSuggestions:\n" + "\n".join(f"- {s}" for s in data["suggestions"])
        columns = {"label": "Factor", "value": "Value %", "score": "Score", "effective_weight": "Weight %"}
        return Rendered(f"{text}\n\n*{data['disclaimer']}*", [table("Health score factors", rows, columns)])

    @staticmethod
    def _comparison(data, money):
        lines = []
        for row in data["metrics"]:
            pct = f" ({row['change_pct']:+.1f}%)" if row["change_pct"] is not None else ""
            lines.append(
                f"- {row['metric']}: {money(row['current'])} versus {money(row['previous'])}, "
                f"change {money(row['change'])}{pct}"
            )
        columns = {
            "metric": "Metric",
            "current": "This month",
            "previous": "Last month",
            "change": "Change",
            "change_pct": "Change %",
        }
        return Rendered(
            f"This month to date ({day(data['current_start'])} to {day(data['current_end'])}) against the same "
            f"days last month ({day(data['previous_start'])} to {day(data['previous_end'])}):\n\n" + "\n".join(lines),
            [table("Month comparison", data["metrics"], columns, ["current", "previous", "change"])],
            [
                chart(
                    "bar_grouped",
                    "This month and last month",
                    data["metrics"],
                    "metric",
                    {"current": "This month", "previous": "Last month"},
                )
            ],
        )

    @staticmethod
    def _report(data, money):
        if data["report_type"] == "top-customers":
            rows = data["rows"]
            if not rows:
                return Rendered("No customers were invoiced in this period.")
            lines = [f"{n}. **{r['customer']}** - {money(r['invoiced'])}" for n, r in enumerate(rows, start=1)]
            columns = {"customer": "Customer", "invoices": "Invoices", "invoiced": "Invoiced", "paid": "Paid"}
            return Rendered(
                f"Top {len(rows)} customers by invoiced amount, {span(data)}:\n\n" + "\n".join(lines),
                [table("Top customers", rows, columns, ["invoiced", "paid"])],
                [chart("bar_h", "Top customers by invoiced amount", rows, "customer", {"invoiced": "Invoiced"})],
            )
        if data["report_type"] == "aging":
            return OverdueAgent._aging(data, money)
        totals = ", ".join(f"{k.replace('_', ' ')} {money(v)}" for k, v in data["totals"].items())
        return Rendered(
            f"{data['title']} ({data['period']}): {data['row_count']} rows"
            + (f"; totals: {totals}." if totals else "."),
            downloads=[{"label": data["title"], "report_type": data["report_type"]}],
        )

    @staticmethod
    def _invoices(data, money):
        customers = len({i["customer"] for i in data["invoices"]})
        if data["due_by"]:
            text = (
                f"**{data['count']} invoices** worth {money(data['total_balance'])} fall due by {day(data['due_by'])}"
            )
        elif data["status"] in ("Paid", "Draft", "Cancelled"):
            text = (
                f"**{data['count']} {data['status'].lower()} invoices** with a total of {money(data['total_amount'])}"
            )
        else:
            text = f"**{data['count']} matching invoices** with {money(data['total_balance'])} still open"
        return Rendered(
            text + (f", from {customers} customers." if data["count"] == len(data["invoices"]) else "."),
            [
                table(
                    "Invoices", data["invoices"], {**INVOICE_COLUMNS, "status": "Status"}, ["total", "paid", "balance"]
                )
            ],
        )

    @staticmethod
    def _invoice(data, money):
        late = f" It is {data['days_overdue']} days overdue." if data["days_overdue"] else ""
        return Rendered(
            f"**{data['invoice_number']}** for {data['customer']} is **{data['status']}**: total "
            f"{money(data['total'], data['currency'])}, paid {money(data['paid'], data['currency'])}, "
            f"balance {money(data['balance'], data['currency'])}, "
            f"due {day(data['due_date'])}.{late}",
            [
                table(
                    f"Items of {data['invoice_number']}",
                    data["items"],
                    {
                        "description": "Description",
                        "quantity": "Quantity",
                        "unit_price": "Unit price",
                        "line_total": "Amount",
                    },
                    ["unit_price", "line_total"],
                ),
                table(f"Payments on {data['invoice_number']}", data["payments"], PAYMENT_COLUMNS, ["amount"]),
            ],
        )

    @staticmethod
    def _customer(data, money):
        if data["scope"] != "customer":
            return OverdueAgent._debtors(data, money)
        row = data["customers"][0]
        return Rendered(
            f"**{row['customer']}** owes **{money(row['outstanding'])}** on {row['open_invoices']} open "
            f"invoice(s), of which {money(row['overdue'])} is overdue."
        )

    @staticmethod
    def _payments(data, money):
        if not data["payments"]:
            return Rendered(f"{data['customer']} has not made any payments yet.")
        return Rendered(
            f"{data['customer']} has made {data['count']} payment(s).",
            [table(f"Payments from {data['customer']}", data["payments"], PAYMENT_COLUMNS, ["amount"])],
        )
