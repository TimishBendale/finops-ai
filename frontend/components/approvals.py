"""Approve and decline controls shared by the assistant and the Approval Center."""

from __future__ import annotations

import streamlit as st

from frontend.components.ui import confirm, run_action
from frontend.services import api_client as api
from frontend.utils.session import can


def decide(approval_id: int, approve: bool, reason: str = "") -> str:
    """Send the decision and describe what really happened."""
    result = api.post(f"/ai/approvals/{approval_id}/decision", {"approve": approve, "reason": reason})
    if not approve:
        return "Request declined. No financial record changed."
    applied, failed = len(result["succeeded"]), result["failed"]
    if failed and not applied:
        raise api.ApiError(f"Nothing was applied. {failed[0]['message']}")
    if failed:
        return f"{applied} applied, {len(failed)} could not be applied: {failed[0]['message']}"
    return f"Approved: {applied} match(es) applied."


def decision_buttons(item: dict, key: str) -> None:
    """Buttons for an open request; the backend checks permission and state again."""
    if not can("reconciliation:approve"):
        st.caption("Waiting for an administrator.")
        return
    if blocked := item.get("blocked"):
        st.caption(blocked)
    a, b, c = st.columns([1, 1, 3], vertical_alignment="bottom")
    reason = c.text_input("Reason for declining (optional)", key=f"{key}-why", max_chars=300)
    if a.button("Approve", key=f"{key}-yes", type="primary", width="stretch", disabled=bool(blocked)):
        confirm(
            f"{item['summary']}? Payments may be recorded and invoice balances updated.",
            lambda: decide(item["id"], True),
            "Approved.",
            "Approve",
        )
    if b.button("Decline", key=f"{key}-no", width="stretch"):
        run_action(lambda: decide(item["id"], False, reason), "Request declined.")
