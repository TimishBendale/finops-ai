"""Approval Center: what the agents propose, why, and what it would change."""

from datetime import datetime

import streamlit as st

from frontend.components.approvals import decision_buttons
from frontend.components.ui import api_errors, badge, data_table, empty_state, page_header
from frontend.services import api_client as api
from frontend.utils.constants import REFRESH_SECONDS
from frontend.utils.formatting import money, nice_date, safe_markdown

EVIDENCE = {
    "transaction": "Bank transaction",
    "date": "Date",
    "party": "Party",
    "amount": "Amount",
    "proposed_action": "Suggested action",
    "confidence": "Confidence",
    "status": "Status",
    "why": "Evidence",
}


def impact_text(impact: dict | None) -> str:
    """One sentence about the expected financial effect."""
    if not impact:
        return "The expected impact was not recorded for this request."
    parts = []
    if impact["payments_to_record"]:
        amounts = " and ".join(money(value, code) for code, value in impact["amounts"].items())
        invoices = ", ".join(impact["invoices"][:5]) + (" ..." if len(impact["invoices"]) > 5 else "")
        parts.append(
            f"records {impact['payments_to_record']} payment(s) of {amounts} and lowers the balance of {invoices}"
        )
    if impact["records_to_link"]:
        parts.append(f"links {impact['records_to_link']} transaction(s) to existing records without changing amounts")
    return f"Approval {' and '.join(parts)}." if parts else "Nothing is left to apply."


def render(item: dict) -> None:
    """One request with its evidence, impact and outcome."""
    waiting = item["status"] == "Pending"
    with st.container(border=True):
        st.markdown(f"**{safe_markdown(item['summary'])}** {badge(item['status'])}", unsafe_allow_html=True)
        st.caption(
            f"Requested by {item['requested_by']} on {nice_date(item['created_at'])}"
            + (f". Expires {nice_date(item['expires_at'])}" if waiting else "")
            + (f". Decided by {item['decided_by']} on {nice_date(item['decided_at'])}" if item["decided_by"] else "")
        )
        st.markdown(f"**Expected impact:** {safe_markdown(impact_text(item['impact']))}")
        if item.get("reason"):
            st.markdown(f"**Reason for declining:** {safe_markdown(item['reason'])}")
        if (result := item["result"]) and item["status"] == "Approved":
            st.markdown(f"**Outcome:** {result['applied']} applied, {len(result['failed'])} failed.")
            for message in dict.fromkeys(result["failed"]):
                st.warning(message)
        with st.expander(f"Evidence ({len(item['evidence'])} matches)", expanded=waiting):
            rows = [
                {
                    **r,
                    "transaction": r["bank_transaction"]["external_id"],
                    "date": r["bank_transaction"]["transaction_date"],
                    "party": r["bank_transaction"]["customer_name"] or r["bank_transaction"]["description"],
                    "amount": r["bank_transaction"]["amount"],
                    "currency": r["bank_transaction"]["currency"],
                    "confidence": f"{float(r['confidence']):.0f}%",
                    "why": "; ".join(r["reasons"]),
                }
                for r in item["evidence"]
            ]
            data_table(rows, EVIDENCE, money=["amount"], dates=["date"], status="status", key=f"evidence-{item['id']}")
        if waiting:
            decision_buttons(item, f"center-{item['id']}")


@st.fragment(run_every=REFRESH_SECONDS)
def watch(shown: list[int]) -> None:
    """Reload when requests arrive or are decided elsewhere, without disturbing anything until then."""
    with api_errors():
        if [i["id"] for i in api.get("/ai/approvals")] != shown:
            st.rerun()
        st.caption(f"Updated {datetime.now():%H:%M:%S}. New requests are checked for every {REFRESH_SECONDS} seconds.")


page_header("Approval Center", "Changes proposed by AI agents. Nothing is applied until an administrator approves.")
with api_errors():
    waiting = api.get("/ai/approvals")
    watch([i["id"] for i in waiting])
    items = api.get("/ai/approvals", include_decided=True)
    open_tab, history_tab = st.tabs([f"Waiting ({len(waiting)})", "History"])
    with open_tab:
        for item in waiting:
            render(item)
        if not waiting:
            empty_state(
                "Nothing is waiting", "Ask the AI Assistant to reconcile your bank transactions to create a request."
            )
    with history_tab:
        decided = [i for i in items if i["status"] != "Pending"]
        for item in decided:
            render(item)
        if not decided:
            empty_state("No decisions yet", "Approved, declined and expired requests appear here.")
        st.caption("The 50 most recent requests are shown. Administrators find every decision in the Audit Logs.")
