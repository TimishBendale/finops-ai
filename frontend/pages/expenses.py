"""Expense management."""

import uuid
from datetime import date

import streamlit as st

from frontend.components import charts
from frontend.components.filters import optional_dates, period_filter
from frontend.components.ui import (
    api_errors,
    confirm,
    currency_inputs,
    current_page,
    data_table,
    dialog,
    empty_state,
    export_buttons,
    kpi_cards,
    page_header,
    pager,
    run_action,
)
from frontend.services import api_client as api
from frontend.utils.constants import CATEGORIES, METHODS
from frontend.utils.formatting import compact_money, num
from frontend.utils.session import can


@dialog("Expense")
def expense_form(existing: dict | None = None) -> None:
    """Create or edit an expense."""
    e = existing or {}
    money_in = currency_inputs("expense", existing)  # outside the form, so the rate field can appear
    with st.form("expense", border=False):
        a, b = st.columns(2)
        when = a.date_input(
            "Date", date.fromisoformat(e["expense_date"]) if e else date.today(), max_value=date.today()
        )
        category = b.selectbox("Category", CATEGORIES, CATEGORIES.index(e["category"]) if e else 0)
        vendor = a.text_input("Vendor *", e.get("vendor", ""))
        amount = b.number_input("Amount *", value=num(e.get("amount")), step=10.0)
        method = a.selectbox("Payment method", METHODS, METHODS.index(e["payment_method"]) if e else 0)
        reference = b.text_input("Reference", e.get("reference", ""))
        text = st.text_input("Description", e.get("description", ""))
        if st.form_submit_button("Save expense", type="primary"):
            body = {
                "expense_date": when.isoformat(),
                "category": category,
                "vendor": vendor,
                "description": text,
                "amount": f"{amount:.2f}",
                "payment_method": method,
                "reference": reference,
                **money_in,
            }
            if existing:
                run_action(lambda: api.put(f"/expenses/{e['id']}", body), "Expense updated.")
            else:
                headers = {"Idempotency-Key": st.session_state["expense_key"]}
                run_action(lambda: api.post("/expenses", body, headers=headers), "Expense added.")


page_header("Expenses", "Record spending and see where the money goes.")
records_tab, analysis_tab = st.tabs(["Records", "Analysis"])
with records_tab:
    a, b, c, d = st.columns([2.2, 1.6, 1.2, 2], vertical_alignment="bottom")
    search = a.text_input("Search", placeholder="Vendor, description or reference")
    category = b.selectbox("Category", ["All", *CATEGORIES])
    status = c.selectbox("Status", ["All", "Pending", "Approved"])
    with d:
        dates = optional_dates("Spent between", "expense_dates")
    filters = {
        "search": search,
        "category": None if category == "All" else category,
        "status": None if status == "All" else status,
        **dates,
    }
    a, _, b = st.columns([2, 3, 1.4], vertical_alignment="bottom")
    with a:
        export_buttons("/expenses/export", "expenses", **filters)
    if can("expense:write") and b.button("Add expense", type="primary", icon=":material/add:", width="stretch"):
        st.session_state["expense_key"] = uuid.uuid4().hex  # one key per opened form: a double click saves once
        expense_form()
    with api_errors():
        data = api.get("/expenses", page=current_page("expenses_page", *filters.values()), page_size=25, **filters)
        if not data["items"]:
            empty_state("No expenses found", "Change the filters or add an expense.")
        else:
            picked = data_table(
                data["items"],
                {
                    "expense_date": "Date",
                    "category": "Category",
                    "vendor": "Vendor",
                    "description": "Description",
                    "reference": "Reference",
                    "status": "Status",
                    "amount": "Amount",
                },
                money=["amount"],
                dates=["expense_date"],
                status="status",
                selectable=True,
                key="expenses_table",
            )
            pager(data, "expenses_page")
            if picked:
                expense = data["items"][picked[0]]
                path, approved = f"/expenses/{expense['id']}", expense["status"] == "Approved"
                editable = can("expense:write") and (not approved or can("expense:approve"))
                a, b, c, _ = st.columns([1, 1, 1, 3])
                if editable and a.button("Edit", icon=":material/edit:", width="stretch"):
                    expense_form(expense)
                if (
                    can("expense:approve")
                    and not approved
                    and b.button("Approve", icon=":material/check:", width="stretch")
                ):
                    run_action(lambda: api.post(f"{path}/approve"), "Expense approved.")
                if editable and c.button("Delete", icon=":material/delete:", width="stretch"):
                    confirm(
                        f"Delete the expense from {expense['vendor']}?",
                        lambda: api.delete(path),
                        "Expense deleted.",
                        "Delete",
                    )
                if can("expense:write") and not editable:
                    st.info("Approved expenses can only be changed by an administrator.")
with analysis_tab:
    params = period_filter("expense_analysis")
    if params:
        with api_errors():
            with st.spinner("Analysing expenses ..."):
                result = api.get("/expenses/analysis", **params)
            changes = result["changes"]
            rising = [r for r in changes["categories"] if r["significant"]]
            top = result["by_category"][0] if result["by_category"] else None
            kpi_cards(
                [
                    {"label": "Total expenses", "value": compact_money(result["total"])},
                    {
                        "label": "Largest category",
                        "value": top["category"] if top else "-",
                        "note": compact_money(top["amount"]) if top else "",
                    },
                    {
                        "label": "Categories up 25% or more",
                        "value": str(len(rising)),
                        "tone": "bad" if rising else "good",
                        "note": f"{changes['month']} against the {changes['baseline_months']}-month average",
                    },
                ]
            )
            a, b = st.columns(2)
            with a:
                charts.show(
                    charts.grouped_bars(
                        result["by_month"], "month", {"amount": "Expenses"}, "Expenses by month", (charts.ORANGE,)
                    ),
                    "exp-month",
                )
            with b:
                charts.show(
                    charts.horizontal_bars(
                        result["by_category"], "category", "amount", "Expenses by category", charts.ORANGE
                    ),
                    "exp-cat",
                )
            st.markdown("**Latest complete month against its recent average**")
            data_table(
                changes["categories"],
                {
                    "category": "Category",
                    "latest_month": "Latest month",
                    "baseline_average": "Average",
                    "change": "Change",
                    "change_pct": "Change %",
                },
                money=["latest_month", "baseline_average", "change"],
                key="exp-changes",
            )
