"""Customer management."""

import streamlit as st

from frontend.components.ui import (
    api_errors,
    badge,
    confirm,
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
from frontend.utils.formatting import compact_money, money, num
from frontend.utils.session import can


def refresh_options() -> None:
    """Invalidate the cached customer list used by other pages."""
    st.session_state["customers_version"] = st.session_state.get("customers_version", 0) + 1


@dialog("Customer", width="large")
def customer_form(existing: dict | None = None) -> None:
    """Create or edit a customer."""
    c = existing or {"payment_terms_days": api.get("/settings")["default_payment_terms_days"]}
    with st.form("customer", border=False):
        a, b = st.columns(2)
        body = {
            "company_name": a.text_input("Company name *", c.get("company_name", "")),
            "customer_name": b.text_input("Contact person *", c.get("customer_name", "")),
            "email": a.text_input("Email *", c.get("email", "")),
            "phone": b.text_input("Phone", c.get("phone", "")),
            "billing_address": st.text_input("Billing address", c.get("billing_address", "")),
        }
        a, b = st.columns(2)
        body |= {
            "city": a.text_input("City", c.get("city", "")),
            "state": b.text_input("State", c.get("state", "")),
            "country": a.text_input("Country", c.get("country", "")),
            "postal_code": b.text_input("Postal code", c.get("postal_code", "")),
            "payment_terms_days": a.number_input("Payment terms (days)", value=c["payment_terms_days"]),
            "credit_limit": f"{b.number_input('Credit limit', value=num(c.get('credit_limit')), step=500.0):.2f}",
            "status": c.get("status", "Active"),
        }
        if st.form_submit_button("Save customer", type="primary"):
            refresh_options()
            if existing:
                run_action(lambda: api.put(f"/customers/{c['id']}", body), "Customer updated.")
            else:
                run_action(lambda: api.post("/customers", body), "Customer added.")


page_header("Customers", "Contacts, balances and payment history.")
a, b, c, d = st.columns([3, 1.2, 1.8, 1.2], vertical_alignment="bottom")
search = a.text_input("Search", placeholder="Company, contact, email or city")
status = b.selectbox("Status", ["All", "Active", "Inactive"])
filters = {"search": search, "status": None if status == "All" else status}
with c:
    export_buttons("/customers/export", "customers", **filters)
if can("customer:write") and d.button("Add customer", type="primary", icon=":material/add:", width="stretch"):
    customer_form()

with api_errors():
    data = api.get("/customers", page=current_page("customers_page", search, status), page_size=25, **filters)
    if not data["items"]:
        empty_state("No customers found", "Change the search or add a new customer.")
    else:
        picked = data_table(
            data["items"],
            {
                "company_name": "Company",
                "customer_name": "Contact",
                "email": "Email",
                "city": "City",
                "country": "Country",
                "status": "Status",
                "outstanding_balance": "Outstanding",
                "overdue_balance": "Overdue",
            },
            money=["outstanding_balance", "overdue_balance"],
            status="status",
            selectable=True,
            key="customers_table",
        )
        pager(data, "customers_page")
        if not picked:
            st.info("Select a row to see invoices, payments and actions.", icon=":material/touch_app:")
        else:
            customer = api.get(f"/customers/{data['items'][picked[0]]['id']}")
            st.divider()
            st.subheader(customer["company_name"], anchor=False)
            st.markdown(badge(customer["status"]), unsafe_allow_html=True)
            place = ", ".join(
                filter(None, (customer[k] for k in ("billing_address", "city", "state", "postal_code", "country")))
            )
            st.text(
                f"{customer['customer_name']} | {customer['email']} | {customer['phone'] or 'no phone'}\n{place}\n"
                f"Terms: {customer['payment_terms_days']} days | Credit limit: {money(customer['credit_limit'])}"
            )
            kpi_cards(
                [
                    {"label": "Total invoiced", "value": compact_money(customer["total_invoiced"])},
                    {"label": "Total paid", "value": compact_money(customer["total_paid"]), "tone": "good"},
                    {"label": "Outstanding", "value": compact_money(customer["outstanding_balance"])},
                    {
                        "label": "Overdue",
                        "value": compact_money(customer["overdue_balance"]),
                        "tone": "bad" if num(customer["overdue_balance"]) else "",
                    },
                ]
            )
            if num(customer["credit_limit"]) and num(customer["outstanding_balance"]) > num(customer["credit_limit"]):
                st.warning("The outstanding balance is above this customer's credit limit.")
            if can("customer:write"):
                x, y, z, _ = st.columns([1, 1.2, 1, 3])
                path = f"/customers/{customer['id']}"
                if x.button("Edit", icon=":material/edit:", width="stretch"):
                    customer_form(customer)
                if customer["status"] == "Active":
                    if y.button("Deactivate", icon=":material/block:", width="stretch"):
                        refresh_options()
                        confirm(
                            "Deactivated customers keep their history but cannot receive new invoices.",
                            lambda: api.post(f"{path}/deactivate"),
                            "Customer deactivated.",
                            "Deactivate",
                        )
                elif y.button("Activate", icon=":material/check:", width="stretch"):
                    refresh_options()
                    run_action(lambda: api.post(f"{path}/activate"), "Customer activated.")
                if z.button("Delete", icon=":material/delete:", width="stretch"):
                    refresh_options()
                    confirm(
                        "Delete this customer permanently? This only works without invoices or payments.",
                        lambda: api.delete(path),
                        "Customer deleted.",
                        "Delete",
                    )
            invoices_tab, overdue_tab, payments_tab = st.tabs(["Invoices", "Overdue", "Payments"])
            columns = {
                "invoice_number": "Invoice",
                "issue_date": "Issued",
                "due_date": "Due",
                "status": "Status",
                "total_amount": "Total",
                "amount_paid": "Paid",
                "balance": "Balance",
            }
            overdue = [i for i in customer["invoices"] if i["status"] == "Overdue"]
            for tab, rows, key in ((invoices_tab, customer["invoices"], "ci"), (overdue_tab, overdue, "co")):
                with tab:
                    if rows:
                        data_table(
                            rows,
                            columns,
                            money=["total_amount", "amount_paid", "balance"],
                            dates=["issue_date", "due_date"],
                            status="status",
                            key=key,
                        )
                    else:
                        empty_state("No invoices here", "There is nothing to show for this customer.")
            with payments_tab:
                if customer["payments"]:
                    data_table(
                        customer["payments"],
                        {
                            "payment_date": "Date",
                            "invoice_number": "Invoice",
                            "payment_method": "Method",
                            "transaction_reference": "Reference",
                            "amount": "Amount",
                        },
                        money=["amount"],
                        dates=["payment_date"],
                        key="cp",
                    )
                else:
                    empty_state("No payments yet", "Payments appear here once recorded.")
