"""Financial reports."""

import streamlit as st

from frontend.components.filters import period_filter
from frontend.components.ui import api_errors, data_table, empty_state, export_buttons, page_header
from frontend.services import api_client as api
from frontend.utils.formatting import money
from frontend.utils.session import can

REPORTS = {
    "Financial performance summary": "performance",
    "Invoice summary": "invoices",
    "Payment history": "payments",
    "Outstanding balances": "outstanding",
    "Accounts receivable aging": "aging",
    "Customer statement": "customer-statement",
    "Monthly cash flow": "cash-flow",
    "Income and expense summary": "income-expense",
    "Expense category report": "expenses",
}
if can("reconciliation:read"):
    REPORTS["Reconciliation summary"] = "reconciliation"

page_header("Reports", "Preview any report, then download it as PDF, Excel or CSV.")
label = st.selectbox("Report", list(REPORTS))
kind = REPORTS[label]
params = {} if kind in ("aging", "outstanding") else period_filter("reports")
with api_errors():
    if kind == "customer-statement" and params:
        options = api.customer_options()
        customer = st.selectbox("Customer", sorted(options, key=options.get), format_func=options.get)
        params["customer_id"] = customer
    if params is not None:
        with st.spinner("Building the report ..."):
            report = api.get(f"/reports/{kind}", **params)
        st.subheader(report["title"], anchor=False)
        st.caption(f"{report['organization']} | {report['period']} | {report['currency']}")
        left, _ = st.columns([2, 3])
        with left:
            export_buttons(f"/reports/{kind}", kind, ("pdf", "xlsx", "csv"), **params)
        if report["summary"]:
            rows = [
                {"label": s["label"], "value": money(s["value"]) if isinstance(s["value"], float) else str(s["value"])}
                for s in report["summary"]
            ]
            data_table(rows, {"label": "Summary", "value": "Value"}, key="report_summary")
        columns = {c["key"]: c["label"] for c in report["columns"]}
        if report["rows"]:
            data_table(
                report["rows"],
                columns,
                money=[c["key"] for c in report["columns"] if c["kind"] == "money"],
                dates=[c["key"] for c in report["columns"] if c["kind"] == "date"],
                status="status" if "status" in columns else None,
                key=f"report_{kind}",
            )
        else:
            empty_state("No records", "Choose a different period.")
        if report["totals"]:
            totals = " | ".join(f"{columns[k]}: **{money(v)}**" for k, v in report["totals"].items())
            st.markdown(f"Totals - {totals}".replace("$", "\\$"))
        if report["note"]:
            st.caption(report["note"])
