"""Agent 6: anomaly detection."""

from __future__ import annotations

from backend.app.agents.base import Rendered, SpecialistAgent, call, table

COLUMNS = {
    "type": "Finding",
    "severity": "Priority",
    "record": "Record",
    "party": "Party",
    "date": "Date",
    "amount": "Amount",
    "reason": "Why it was flagged",
}


class AnomalyAgent(SpecialistAgent):
    """Flags unusual or inconsistent records for human review."""

    name = "anomaly_agent"
    title = "Anomaly detection"
    description = "possible duplicate payments, unusual amounts and inconsistent records"
    prompt = (
        "You are the anomaly detection agent. Explain which records were flagged and by which rule. "
        "Never state or imply that a flagged record is proven fraud."
    )
    tools = ("detect_anomalies", "detect_duplicate_payments")

    def plan(self, intents, params):
        # The full scan already includes the duplicate check.
        return [call("detect_anomalies" if "anomalies" in intents else "detect_duplicate_payments")]

    def render(self, tool, data, money):
        subject = "possible duplicate payment(s)" if tool == "detect_duplicate_payments" else "record(s)"
        if not data["count"]:
            return Rendered(f"No {subject} were flagged in the last 12 months.")
        kinds: dict[str, int] = {}
        for flag in data["flags"]:
            kinds[flag["type"]] = kinds.get(flag["type"], 0) + 1
        lines = "\n".join(f"- {kind}: {count}" for kind, count in kinds.items())
        return Rendered(
            f"I flagged **{data['count']} {subject}** from the last 12 months for review:\n\n{lines}\n\n"
            f"*{data['disclaimer']}*",
            [table("Flagged records", data["flags"], COLUMNS, ["amount"])],
        )
