"""Invoice management."""

import uuid
from datetime import date, timedelta

import streamlit as st

from frontend.components.filters import optional_dates
from frontend.components.ui import (
    api_errors,
    badge,
    confirm,
    currency_inputs,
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
from frontend.utils.formatting import money, num
from frontend.utils.session import can

STATUSES = ["All", "Draft", "Pending", "Partially Paid", "Paid", "Overdue", "Cancelled"]


def open_form(existing: dict | None = None) -> None:
    """Start with fresh item rows, then show the dialog."""
    items = existing["items"] if existing else [{"description": "", "quantity": 1, "unit_price": 0}]
    # Each row has its own id, so removing one never shifts the values of the others.
    st.session_state["invoice_rows"] = {uuid.uuid4().hex: item for item in items}
    st.session_state["invoice_key"] = uuid.uuid4().hex  # one key per opened form: a double click saves once
    invoice_form(existing)


def item_rows() -> list[dict]:
    """Editable invoice items. Returns every row the user has started."""
    rows = st.session_state["invoice_rows"]
    widths = [5, 1.6, 2, 0.7]
    for column, label in zip(st.columns(widths), ("Description", "Quantity", "Unit price", ""), strict=True):
        column.caption(label)
    lines = []
    for number, (row, item) in enumerate(rows.items(), start=1):
        a, b, c, d = st.columns(widths, vertical_alignment="center")
        hide = {"label_visibility": "collapsed"}
        text = a.text_input(f"Description {number}", item["description"], key=f"text-{row}", **hide)
        quantity = b.number_input(f"Quantity {number}", value=num(item["quantity"]), key=f"qty-{row}", **hide)
        price = c.number_input(f"Unit price {number}", value=num(item["unit_price"]), key=f"price-{row}", **hide)
        d.button(
            "",
            key=f"remove-{row}",
            icon=":material/delete:",
            help=f"Remove item {number}",
            disabled=len(rows) == 1,
            on_click=rows.pop,
            args=(row,),
        )
        if text.strip() or price:
            lines.append({"description": text.strip(), "quantity": f"{quantity:.2f}", "unit_price": f"{price:.2f}"})

    def add_row() -> None:
        rows[uuid.uuid4().hex] = {"description": "", "quantity": 1, "unit_price": 0}

    st.button("Add item", icon=":material/add:", on_click=add_row)
    return lines


@dialog("Invoice", width="large")
def invoice_form(existing: dict | None = None) -> None:
    """Create or edit an invoice. The server computes the binding totals."""
    customers = api.active_customers()
    options = {key: customer["company_name"] for key, customer in customers.items()}
    if existing:
        options.setdefault(existing["customer_id"], existing["customer_name"])
    if not options:
        st.warning("Add an active customer first.")
        return
    preferences = api.get("/settings")
    ids = sorted(options, key=options.get)
    customer_id = st.selectbox(
        "Customer", ids, format_func=options.get, index=ids.index(existing["customer_id"]) if existing else 0
    )
    a, b, c, d = st.columns(4)
    issued = a.date_input("Issue date", date.fromisoformat(existing["issue_date"]) if existing else date.today())
    default_terms = preferences["default_payment_terms_days"]
    terms = timedelta(days=customers.get(customer_id, {}).get("payment_terms_days", default_terms))
    due = b.date_input("Due date", date.fromisoformat(existing["due_date"]) if existing else issued + terms)
    discount = c.number_input("Discount amount", value=num(existing["discount"]) if existing else 0.0, step=10.0)
    tax = d.number_input(
        "Tax %", value=num(existing["tax_rate"] if existing else preferences["default_tax_rate"]), step=0.25
    )
    money_in = currency_inputs("invoice", existing)
    lines = item_rows()
    notes = st.text_area("Notes", existing["notes"] if existing else "", height=70)
    subtotal = sum(num(i["quantity"]) * num(i["unit_price"]) for i in lines)
    st.markdown(
        f"**Estimated total: {money(max(subtotal - discount, 0) * (1 + tax / 100), money_in['currency'])}**".replace(
            "$", "\\$"
        )
    )
    can_draft = existing is None or existing["payment_state"] == "Draft"
    x, y = st.columns(2)
    draft = can_draft and x.button("Save as draft", width="stretch")
    if y.button("Save and issue" if can_draft else "Save changes", type="primary", width="stretch") or draft:
        body = {
            "customer_id": customer_id,
            "issue_date": issued.isoformat(),
            "due_date": due.isoformat(),
            "items": lines,
            "discount": f"{discount:.2f}",
            "tax_rate": f"{tax:.2f}",
            "notes": notes,
            "is_draft": draft,
            **money_in,
        }
        if not lines or not all(line["description"] for line in lines):
            st.error("Every item needs a description.")
        elif existing:
            run_action(lambda: api.put(f"/invoices/{existing['id']}", body), "Invoice updated.")
        else:
            headers = {"Idempotency-Key": st.session_state["invoice_key"]}
            run_action(lambda: api.post("/invoices", body, headers=headers), "Invoice created.")


page_header("Invoices", "Create, track and download invoices.")
a, b, c, d = st.columns([2, 1.3, 2, 2], vertical_alignment="bottom")
search = a.text_input("Invoice number", placeholder="INV-2026-0001")
status = b.selectbox(
    "Status", STATUSES, help="An unpaid or partially paid invoice counts as Overdue once its due date has passed."
)
options = api.customer_options()
customer = c.selectbox(
    "Customer",
    [None, *sorted(options, key=options.get)],
    format_func=lambda i: "All customers" if i is None else options[i],
)
with d:
    dates = optional_dates("Issued between", "invoice_dates")
filters = {"search": search, "status": None if status == "All" else status, "customer_id": customer, **dates}
a, _, b = st.columns([2, 3, 1.4], vertical_alignment="bottom")
with a:
    export_buttons("/invoices/export", "invoices", **filters)
if can("invoice:write") and b.button("New invoice", type="primary", icon=":material/add:", width="stretch"):
    with api_errors():
        open_form()

with api_errors():
    data = api.get("/invoices", page=current_page("invoices_page", *filters.values()), page_size=25, **filters)
    if not data["items"]:
        empty_state("No invoices found", "Change the filters or create an invoice.")
    else:
        picked = data_table(
            data["items"],
            {
                "invoice_number": "Invoice",
                "customer_name": "Customer",
                "issue_date": "Issued",
                "due_date": "Due",
                "status": "Status",
                "days_overdue": "Days overdue",
                "total_amount": "Total",
                "amount_paid": "Paid",
                "balance": "Balance",
            },
            money=["total_amount", "amount_paid", "balance"],
            dates=["issue_date", "due_date"],
            status="status",
            selectable=True,
            key="invoices_table",
        )
        pager(data, "invoices_page")
        if not picked:
            st.info("Select a row to see details and actions.", icon=":material/touch_app:")
        else:
            invoice = api.get(f"/invoices/{data['items'][picked[0]]['id']}")
            path, state = f"/invoices/{invoice['id']}", invoice["payment_state"]
            st.divider()
            st.subheader(f"{invoice['invoice_number']} - {invoice['customer_name']}", anchor=False)
            st.markdown(badge(invoice["status"]), unsafe_allow_html=True)
            buttons = st.columns(5)
            buttons[0].download_button(
                "PDF",
                api.file_loader(f"{path}/pdf"),
                f"{invoice['invoice_number']}.pdf",
                "application/pdf",
                icon=":material/download:",
                on_click="ignore",
                width="stretch",
            )
            if can("invoice:write"):
                if state in ("Draft", "Pending") and buttons[1].button("Edit", icon=":material/edit:", width="stretch"):
                    open_form(invoice)
                if state == "Draft" and buttons[2].button("Issue", icon=":material/send:", width="stretch"):
                    run_action(lambda: api.post(f"{path}/issue"), "Invoice issued.")
                if state in ("Draft", "Pending") and buttons[3].button(
                    "Cancel invoice", icon=":material/block:", width="stretch"
                ):
                    confirm(
                        f"Cancel {invoice['invoice_number']}? This cannot be undone.",
                        lambda: api.post(f"{path}/cancel"),
                        "Invoice cancelled.",
                        "Cancel invoice",
                    )
                if state == "Draft" and buttons[4].button("Delete", icon=":material/delete:", width="stretch"):
                    confirm(
                        f"Delete draft {invoice['invoice_number']} permanently?",
                        lambda: api.delete(path),
                        "Draft deleted.",
                        "Delete",
                    )
            left, right = st.columns([2, 1])
            with left:
                data_table(
                    [{**item, "currency": invoice["currency"]} for item in invoice["items"]],
                    {
                        "description": "Description",
                        "quantity": "Quantity",
                        "unit_price": "Unit price",
                        "line_total": "Amount",
                    },
                    money=["unit_price", "line_total"],
                    key="invoice_lines",
                )
                if invoice["payments"]:
                    st.markdown("**Payments**")
                    data_table(
                        invoice["payments"],
                        {
                            "payment_date": "Date",
                            "payment_method": "Method",
                            "transaction_reference": "Reference",
                            "status": "Status",
                            "amount": "Amount",
                        },
                        money=["amount"],
                        dates=["payment_date"],
                        status="status",
                        key="invoice_payments",
                    )
            with right, st.container(border=True):
                for label, key in (
                    ("Subtotal", "subtotal"),
                    ("Discount", "discount"),
                    (f"Tax ({num(invoice['tax_rate']):g}%)", "tax_amount"),
                    ("Total", "total_amount"),
                    ("Paid", "amount_paid"),
                    ("Balance due", "balance"),
                ):
                    p, q = st.columns(2)
                    p.text(label)
                    q.text(money(invoice[key], invoice["currency"]))
            if invoice["notes"]:
                st.text(f"Notes: {invoice['notes']}")
