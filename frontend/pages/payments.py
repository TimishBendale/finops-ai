"""Payment management."""

import uuid
from datetime import date

import streamlit as st

from frontend.components.filters import optional_dates
from frontend.components.ui import (
    api_errors,
    current_page,
    data_table,
    dialog,
    empty_state,
    export_buttons,
    page_header,
    pager,
    run_action,
)
from frontend.services import api_client as api
from frontend.utils.constants import METHODS
from frontend.utils.formatting import base_currency, money, num
from frontend.utils.session import can


def open_invoices() -> list[dict]:
    """Every invoice that can receive money."""
    rows = []
    for status in ("Overdue", "Pending", "Partially Paid"):
        page = 1
        while True:
            data = api.get("/invoices", status=status, page=page, page_size=200, sort_by="due_date", descending=False)
            rows += data["items"]
            if page >= data["pages"]:
                break
            page += 1
    return rows


@dialog("Record payment")
def payment_form() -> None:
    """Record a payment. One key per opened form makes double clicks harmless."""
    invoices = open_invoices()
    if not invoices:
        st.info("There are no open invoices.")
        return
    invoice = st.selectbox(
        "Invoice",
        invoices,
        format_func=lambda i: (
            f"{i['invoice_number']} - {i['customer_name']} - {money(i['balance'], i['currency'])} due"
        ),
    )
    amount = st.number_input(
        "Amount",
        value=num(invoice["balance"]),
        step=10.0,
        key=f"amount-{invoice['id']}",
        help="Enter less than the balance to record a partial payment.",
    )
    rate, base = None, base_currency()
    if invoice["currency"] != base:
        rate = st.number_input(
            f"{base} per 1 {invoice['currency']} on the payment date",
            value=num(invoice["exchange_rate"]),
            format="%.6f",
            key=f"rate-{invoice['id']}",
            help="Starts at the invoice's rate. The difference is recorded as exchange gain or loss.",
        )
    a, b = st.columns(2)
    earliest = min(date.fromisoformat(invoice["issue_date"]), date.today())
    when = a.date_input("Payment date", date.today(), min_value=earliest, max_value=date.today())
    method = b.selectbox("Method", METHODS)
    reference = st.text_input("Transaction reference", help="Leave empty to generate one.")
    notes = st.text_input("Notes")
    if st.button("Record payment", type="primary", width="stretch"):
        body = {
            "invoice_id": invoice["id"],
            "payment_date": when.isoformat(),
            "amount": f"{amount:.2f}",
            "payment_method": method,
            "transaction_reference": reference,
            "notes": notes,
            "exchange_rate": None if rate is None else f"{rate:.6f}",
        }
        headers = {"Idempotency-Key": st.session_state["payment_key"]}
        run_action(lambda: api.post("/payments", body, headers=headers), "Payment recorded.")


@dialog("Void payment")
def void_form(payment: dict) -> None:
    """Reverse a payment with a reason."""
    st.write(
        f"This reverses {payment['transaction_reference']} and reopens the invoice balance. The payment stays in the history."
    )
    reason = st.text_input("Reason")
    if st.button("Void payment", type="primary", width="stretch"):
        run_action(lambda: api.post(f"/payments/{payment['id']}/void", {"reason": reason}), "Payment voided.")


page_header("Payments", "Money received, partial payments and receipts.")
a, b, c, d = st.columns([2.2, 1.4, 1.2, 2], vertical_alignment="bottom")
search = a.text_input("Search", placeholder="Reference or invoice number")
method = b.selectbox("Method", ["All", *METHODS])
status = c.selectbox("Status", ["All", "Completed", "Voided"])
with d:
    dates = optional_dates("Paid between", "payment_dates")
filters = {
    "search": search,
    "method": None if method == "All" else method,
    "status": None if status == "All" else status,
    **dates,
}
a, _, b = st.columns([2, 3, 1.4], vertical_alignment="bottom")
with a:
    export_buttons("/payments/export", "payments", **filters)
if can("payment:write") and b.button("Record payment", type="primary", icon=":material/add:", width="stretch"):
    st.session_state["payment_key"] = uuid.uuid4().hex
    with api_errors():
        payment_form()

with api_errors():
    data = api.get("/payments", page=current_page("payments_page", *filters.values()), page_size=25, **filters)
    if not data["items"]:
        empty_state("No payments found", "Change the filters or record a payment.")
    else:
        picked = data_table(
            data["items"],
            {
                "payment_date": "Date",
                "transaction_reference": "Reference",
                "invoice_number": "Invoice",
                "customer_name": "Customer",
                "payment_method": "Method",
                "status": "Status",
                "amount": "Amount",
            },
            money=["amount"],
            dates=["payment_date"],
            status="status",
            selectable=True,
            key="payments_table",
        )
        pager(data, "payments_page")
        if not picked:
            st.info("Select a row to download a receipt.", icon=":material/touch_app:")
        else:
            payment = data["items"][picked[0]]
            a, b, _ = st.columns([1.2, 1.2, 4])
            a.download_button(
                "Receipt",
                api.file_loader(f"/payments/{payment['id']}/receipt"),
                f"receipt-{payment['id']:06d}.pdf",
                "application/pdf",
                icon=":material/download:",
                on_click="ignore",
                width="stretch",
            )
            if (
                can("payment:void")
                and payment["status"] == "Completed"
                and b.button("Void", icon=":material/undo:", width="stretch")
            ):
                void_form(payment)
            if payment["notes"]:
                st.text(f"Notes: {payment['notes']}")
