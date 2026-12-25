"""Agent 3: overdue invoice detection and collections."""

from __future__ import annotations

from backend.app.agents.base import Rendered, SpecialistAgent, call, chart, span, table

INVOICE_COLUMNS = {
    "invoice_number": "Invoice",
    "customer": "Customer",
    "due_date": "Due",
    "days_overdue": "Days overdue",
    "total": "Total",
    "paid": "Paid",
    "balance": "Balance",
}


class OverdueAgent(SpecialistAgent):
    """Finds late invoices, ranks debtors and drafts reminders."""

    name = "overdue_agent"
    title = "Overdue invoices and collections"
    description = (
        "overdue invoices, aging, who owes the most, which invoices to collect first, "
        "how reliably customers pay, and payment reminder drafts"
    )
    prompt = (
        "You are the overdue invoice agent. Identify late invoices, rank them with prioritize_collections, "
        "and draft reminders with generate_payment_reminder. Reminders are drafts; they are never sent."
    )
    tools = (
        "get_overdue_invoices",
        "get_customer_balance",
        "generate_payment_reminder",
        "generate_financial_report",
        "get_customer_payment_history",
        "prioritize_collections",
        "get_payment_behaviour",
    )

    def plan(self, intents, params):
        top, customer = params.get("top_n"), params.get("customer")
        calls = []
        if "overdue_invoices" in intents:
            calls.append(call("get_overdue_invoices", min_days=params.get("min_days", 1)))
        if "top_debtors" in intents:
            args = {"limit": top or 5, "overdue_only": "overdue_invoices" in intents or params.get("overdue", False)}
            if (above := params.get("above")) is not None:
                args |= {"above": above, "limit": top or 100}
            # "Who owes the most this month" asks about today, not about invoices issued this month.
            period = params.get("period_args", {}).get("period")
            if period in ("previous_month", "previous_quarter", "current_quarter"):
                args["issued_in"] = period
            calls.append(call("get_customer_balance", **args))
        if "collection_priority" in intents:
            calls.append(call("prioritize_collections", limit=top or 10))
        if "payment_behaviour" in intents:
            calls.append(call("get_payment_behaviour", customer=customer))
        if "aging" in intents:
            calls.append(call("generate_financial_report", report_type="aging"))
        if "reminders" in intents:
            args = {"customer": customer} if customer else {"limit": min(top or 3, 10)}
            calls.append(call("generate_payment_reminder", **args))
        return calls

    def render(self, tool, data, money):
        return {
            "get_overdue_invoices": self._overdue,
            "get_customer_balance": self._debtors,
            "generate_payment_reminder": self._reminders,
            "prioritize_collections": self._priorities,
            "get_payment_behaviour": self._behaviour,
            "generate_financial_report": self._aging,
        }.get(tool, lambda *_: Rendered(""))(data, money)

    @staticmethod
    def _overdue(data, money):
        late = f"more than {data['min_days'] - 1} days " if data["min_days"] > 1 else ""
        if not data["count"]:
            return Rendered(f"No invoices are {late}overdue.")
        oldest = data["invoices"][0]
        return Rendered(
            f"**{data['count']} invoices are {late}overdue**, totalling **{money(data['total_overdue'])}** "
            f"across {data['customers']} customers. The oldest is {oldest['invoice_number']} "
            f"({oldest['customer']}), {oldest['days_overdue']} days late.",
            [table("Overdue invoices", data["invoices"], INVOICE_COLUMNS, ["total", "paid", "balance"])],
        )

    @staticmethod
    def _debtors(data, money):
        rows = data["customers"]
        key = "overdue" if data["scope"] == "overdue" else "outstanding"
        conditions = f" above {money(data['above'])}" if data.get("above") is not None else ""
        if data.get("start"):
            conditions += f" on invoices issued {span(data)}"
        if not rows:
            return Rendered(f"No customer has an {key} balance{conditions}.")
        lines = [f"{n}. **{r['customer']}** - {money(r[key])} {key}" for n, r in enumerate(rows, start=1)]
        columns = {
            "customer": "Customer",
            "open_invoices": "Open invoices",
            "outstanding": "Outstanding",
            "overdue": "Overdue",
            "max_days_overdue": "Oldest (days late)",
        }
        heading = "Customers who owe the most" + (" (overdue)" if key == "overdue" else "")
        intro = f"{heading}:"
        if conditions:
            heading = f"Customers by {key} balance"
            intro = (
                f"**{data['count']} customer(s)** have an {key} balance{conditions}, "
                f"together **{money(data['total'])}**:"
            )
        return Rendered(
            f"{intro}\n\n" + "\n".join(lines),
            [table(heading, rows, columns, ["outstanding", "overdue"])],
            [chart("bar_h", heading, rows, "customer", {key: key.capitalize()})],
        )

    @staticmethod
    def _priorities(data, money):
        rows = data["invoices"]
        if not rows:
            return Rendered("No invoice is overdue, so there is nothing to collect first.")
        lines = [
            f"{n}. **{r['invoice_number']}** ({r['customer']}): {money(r['balance'])}, score {r['score']} "
            f"({r['priority']}). {r['suggested_action']}."
            for n, r in enumerate(rows[:5], start=1)
        ]
        columns = {
            "invoice_number": "Invoice",
            "customer": "Customer",
            "balance": "Balance",
            "days_overdue": "Days overdue",
            "score": "Score",
            "priority": "Priority",
            "why": "Why",
        }
        shown = [{**r, "why": "; ".join(r["reasons"])} for r in rows]
        return Rendered(
            f"Collect these first. {data['count']} invoices are overdue, together {money(data['total_overdue'])}:\n\n"
            + "\n".join(lines)
            + f"\n\n*How the score works: {data['method']}*",
            [table("Collection priorities", shown, columns, ["balance"])],
        )

    @staticmethod
    def _behaviour(data, money):
        rows = data["customers"]
        if not rows:
            return Rendered(
                f"{data['customer'] or 'No customer'} has {'no' if data['customer'] else 'made'} payments yet."
            )
        if data["customer"]:
            r = rows[0]
            if not r["settled_invoices"]:
                return Rendered(f"**{r['customer']}** has not fully paid an invoice yet, so no pattern is known.")
            text = (
                f"**{r['customer']}** - {r['pattern'].lower()}: {r['on_time_pct']:g}% of {r['settled_invoices']} "
                f"settled invoices were paid on time, on average {abs(r['average_delay_days']):g} days "
                f"{'after' if r['average_delay_days'] > 0 else 'before'} the due date. Trend: {r['trend'].lower()}."
            )
        else:
            late = [r for r in rows if r["pattern"] == "Consistently late"]
            lines = [
                f"- **{r['customer']}**: {r['average_delay_days']:g} days late on average, "
                f"{r['on_time_pct']:g}% of {r['settled_invoices']} invoices on time"
                for r in late
            ]
            text = (
                f"**{len(late)} customer(s) consistently pay late** (at least 60% of their settled invoices):\n\n"
                + "\n".join(lines)
                if late
                else "No customer consistently pays late."
            )
            text += f"\n\n*A pattern needs at least {data['minimum_history']} fully paid invoices.*"
        columns = {
            "customer": "Customer",
            "settled_invoices": "Paid invoices",
            "on_time_pct": "On time %",
            "average_delay_days": "Average delay (days)",
            "pattern": "Pattern",
            "trend": "Trend",
        }
        return Rendered(text, [table("Payment behaviour", rows, columns)])

    @staticmethod
    def _reminders(data, money):
        if not data["drafts"]:
            who = data.get("customer") or "Any customer"
            return Rendered(
                f"{who} has no overdue invoices, so no reminder is needed."
                if data.get("customer")
                else "No customer is overdue, so no reminder is needed."
            )
        blocks = [f"**To {d['customer']} - {d['subject']}**\n\n```text\n{d['body']}\n```" for d in data["drafts"]]
        return Rendered(
            f"I drafted {data['count']} payment reminder(s). They are drafts only and have not been sent.\n\n"
            + "\n\n".join(blocks)
        )

    @staticmethod
    def _aging(data, money):
        if data["report_type"] != "aging":
            return Rendered("")
        buckets = [{"bucket": k, "amount": v} for k, v in data["totals"].items() if k != "total"]
        lines = [f"- {b['bucket']}: {money(b['amount'])}" for b in buckets]
        return Rendered(
            f"Receivables total **{money(data['totals'].get('total', 0))}**:\n\n" + "\n".join(lines),
            [table("Receivables by age", buckets, {"bucket": "Age", "amount": "Balance"}, ["amount"])],
            [chart("bar", "Receivables aging", buckets, "bucket", {"amount": "Balance"})],
            [{"label": "Aging report", "report_type": "aging"}],
        )
