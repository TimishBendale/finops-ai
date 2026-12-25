"""Agent 2: payment reconciliation."""

from __future__ import annotations

from backend.app.agents.base import Rendered, SpecialistAgent, call, table


class ReconciliationAgent(SpecialistAgent):
    """Proposes matches between bank transactions, payments and invoices."""

    name = "reconciliation_agent"
    title = "Bank reconciliation"
    description = "matches imported bank transactions to invoices, payments and expenses"
    prompt = (
        "You are the payment reconciliation agent. Run reconcile_transactions, then explain the proposed "
        "matches, confidence scores, duplicates and items needing review. Nothing is applied until an "
        "authorized person approves it."
    )
    tools = ("reconcile_transactions", "detect_duplicate_payments", "get_invoice_by_id")

    def plan(self, intents, params):
        return [call("reconcile_transactions")]

    def render(self, tool, data, money):
        if tool != "reconcile_transactions":
            return Rendered("")
        worth = " and ".join(money(v, c) for c, v in data["suggested_totals"].items()) or money(0)
        text = (
            f"I analysed {data['newly_analyzed']} new bank transaction(s). There are now "
            f"**{data['suggested']} suggested matches** worth {worth}, "
            f"{data['needs_review']} needing review, {data['duplicates']} likely duplicate bank entries and "
            f"{data['unmatched']} without a match.\n\nNo financial record has been changed. "
            "Suggested matches take effect only after approval."
        )
        columns = {
            "transaction": "Transaction",
            "date": "Date",
            "party": "Party",
            "amount": "Amount",
            "proposed_action": "Proposed action",
            "confidence": "Confidence %",
            "status": "Status",
            "reasons": "Why",
        }
        return Rendered(text, [table("Proposed matches", data["proposals"], columns, ["amount"])])
