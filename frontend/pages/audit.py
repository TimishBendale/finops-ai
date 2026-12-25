"""Audit trail (administrators)."""

import streamlit as st

from frontend.components.filters import optional_dates
from frontend.components.ui import api_errors, current_page, data_table, empty_state, page_header, pager
from frontend.services import api_client as api
from frontend.utils.formatting import nice_date

AREAS = {
    "All": None,
    "Sign-in": "auth",
    "Users": "user",
    "Customers": "customer",
    "Invoices": "invoice",
    "Payments": "payment",
    "Expenses": "expense",
    "Bank imports": "bank",
    "Reconciliation": "reconciliation",
    "Approvals": "approval",
    "AI": "ai",
    "Reports": "report",
    "Settings": "settings",
}

page_header("Audit Logs", "Who did what, and when. Entries cannot be edited.")
a, b, c = st.columns(3, vertical_alignment="bottom")
search = a.text_input("User email")
area = b.selectbox("Area", list(AREAS))
with c:
    dates = optional_dates("Between", "audit_dates")
filters = {"search": search, "action": AREAS[area], **dates}
with api_errors():
    data = api.get("/audit-logs", page=current_page("audit_page", *filters.values()), page_size=50, **filters)
    if data["items"]:
        rows = [
            {
                **r,
                "when": nice_date(r["created_at"]),
                "record": f"{r['entity_type']} {r['entity_id'] or ''}".strip(),
                "info": ", ".join(f"{k}: {v}" for k, v in r["details"].items()),
            }
            for r in data["items"]
        ]
        data_table(
            rows,
            {
                "when": "Time",
                "user_email": "User",
                "action": "Action",
                "record": "Record",
                "info": "Details",
                "ip_address": "IP address",
            },
            wide="info",
            key="audit_table",
        )
        pager(data, "audit_page")
    else:
        empty_state("No entries", "Nothing matches these filters.")
