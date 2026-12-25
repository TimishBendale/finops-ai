"""Bank reconciliation."""

import streamlit as st

from frontend.components.filters import optional_dates
from frontend.components.ui import (
    api_errors,
    confirm,
    current_page,
    data_table,
    empty_state,
    export_buttons,
    kpi_cards,
    page_header,
    pager,
    run_action,
)
from frontend.services import api_client as api
from frontend.utils.formatting import base_currency, money, nice_date, num
from frontend.utils.session import can, flash

RECORD_COLUMNS = {
    "external_id": "Transaction",
    "date": "Date",
    "party": "Party",
    "amount": "Amount",
    "proposed_action": "Proposed action",
    "confidence": "Confidence",
    "status": "Status",
    "why": "Why",
}


def flatten(record: dict) -> dict:
    """One table row per reconciliation record."""
    tx = record["bank_transaction"]
    return {
        **record,
        "external_id": tx["external_id"],
        "date": tx["transaction_date"],
        "amount": tx["amount"],
        "currency": tx["currency"],
        "party": tx["customer_name"] or tx["description"],
        "confidence": f"{float(record['confidence']):.0f}%",
        "why": "; ".join(record["reasons"]),
    }


def decide(action: str, ids: list[int], rate: float | None = None) -> None:
    """Send a decision and report partial failures."""
    body = {"record_ids": ids, "exchange_rate": None if rate is None else f"{rate:.6f}"}
    result = api.post(f"/reconciliation/{action}", body)
    st.session_state["decision_failures"] = [f["message"] for f in result["failed"]]
    if not result["succeeded"]:
        raise api.ApiError(result["failed"][0]["message"])


DATE_ORDERS = {"auto": "Detect automatically", "dmy": "Day first (31-12-2026)", "mdy": "Month first (12/31/2026)"}


def import_rows(files: dict, order: str) -> None:
    """Store the new rows, then clear the uploader so the file is not offered again."""
    api.request("POST", "/reconciliation/import", params={"date_order": order}, files=files)
    st.session_state["bank_csv_round"] = st.session_state.get("bank_csv_round", 0) + 1


page_header("Bank Reconciliation", "Import a bank statement, review proposed matches, then approve them.")
for message in st.session_state.pop("decision_failures", []):
    st.warning(message)
with api_errors():
    counts = api.get("/reconciliation/summary")
    kpi_cards(
        {"label": label, "value": str(counts[label]), "tone": tone}
        for label, tone in (
            ("Matched", "good"),
            ("Suggested", ""),
            ("Needs Review", ""),
            ("Duplicate", ""),
            ("Unmatched", "bad" if counts["Unmatched"] else ""),
            ("Rejected", ""),
        )
    )


def difference_note(value: float) -> str:
    """Say which side shows more money: the sign alone is easy to read the wrong way round."""
    if value > 0:
        return "net money the bank shows that your records do not"
    if value < 0:
        return "net money your records show that the bank does not"
    return "both sides net to the same amount"


review_tab, import_tab, manual_tab, history_tab, check_tab = st.tabs(
    ["Review matches", "Import CSV", "Match manually", "History", "Books vs bank"]
)

with import_tab:
    st.write(
        "Expected columns: Transaction ID, Transaction Date (YYYY-MM-DD is safest), Description, Amount, "
        "Transaction Type (Credit or Debit), Reference Number, Customer Name. "
        "An optional Currency column takes codes such as EUR."
    )
    st.download_button(
        "Download sample template",
        api.file_loader("/reconciliation/template"),
        "bank_transactions_template.csv",
        "text/csv",
        icon=":material/download:",
        on_click="ignore",
    )
    order = st.selectbox(
        "Date order in the file",
        list(DATE_ORDERS),
        format_func=DATE_ORDERS.get,
        help="Needed only when a date such as 05-01-2026 could be read two ways.",
    )
    round_ = st.session_state.get("bank_csv_round", 0)
    upload = st.file_uploader("Bank statement (CSV, up to 2 MB)", type="csv", key=f"bank_csv_{round_}")
    if upload:
        with api_errors():
            files = {"file": (upload.name, upload.getvalue(), "text/csv")}
            preview = api.request(
                "POST", "/reconciliation/import", params={"preview": True, "date_order": order}, files=files
            )
            st.write(
                f"{preview['valid_rows']} of {preview['total_rows']} rows are valid; "
                f"{preview['duplicates']} will be skipped because their Transaction ID is already imported."
            )
            if preview["errors"]:
                st.warning("Rows with problems will be skipped.")
                data_table(preview["errors"], {"row": "Line", "message": "Problem"}, key="csv_errors")
            if preview["rows"]:
                data_table(
                    preview["rows"],
                    {
                        "external_id": "Transaction",
                        "transaction_date": "Date",
                        "description": "Description",
                        "amount": "Amount",
                        "currency": "Currency",
                        "transaction_type": "Type",
                        "reference_number": "Reference",
                        "customer_name": "Customer",
                        "import_status": "Import",
                        "note": "Why",
                    },
                    money=["amount"],
                    dates=["transaction_date"],
                    status="import_status",
                    key="csv_preview",
                )
            new = preview["valid_rows"] - preview["duplicates"]
            if new and st.button(f"Import {new} new transactions", type="primary"):
                run_action(lambda: import_rows(files, order), f"Imported {new} transactions.")

with review_tab:
    left, right = st.columns([1.4, 4], vertical_alignment="center")
    if left.button("Analyse unmatched", type="primary", icon=":material/search:", width="stretch"):
        with api_errors():
            with st.spinner("Comparing transactions with invoices, payments and expenses ..."):
                r = api.post("/reconciliation/analyze")
            flash(
                f"Analysed {r['analyzed']}: {r['suggested']} suggested, {r['needs_review']} to review, "
                f"{r['duplicates']} duplicates, {r['unmatched']} unmatched."
            )
            st.rerun()
    right.caption("Analysis only proposes matches. Invoices and payments change after an administrator approves.")
    with api_errors():
        rows = []
        for status in ("Suggested", "Needs Review", "Duplicate"):
            rows += [flatten(r) for r in api.get("/reconciliation/history", status=status, page_size=100)["items"]]
        if not rows:
            empty_state("Nothing to review", "Import a statement or run the analysis.")
        else:
            picked = data_table(
                rows,
                RECORD_COLUMNS,
                money=["amount"],
                dates=["date"],
                status="status",
                selectable=True,
                multi=True,
                key="review_table",
            )
            chosen = [rows[i] for i in picked]
            approvable = [r["id"] for r in chosen if r["status"] != "Duplicate"]
            # A payment on a foreign invoice needs the rate on the day the money arrived.
            foreign = sorted(
                {r["currency"] for r in chosen if r["invoice_currency"] and not r["payment_id"]} - {base_currency()}
            )
            rate = None
            if len(foreign) == 1 and can("reconciliation:approve"):
                rate = st.number_input(
                    f"{base_currency()} per 1 {foreign[0]} on the payment date",
                    value=None,
                    format="%.6f",
                    key=f"approve_rate_{foreign[0]}",
                )
            elif len(foreign) > 1:
                st.info("Approve one foreign currency at a time, because each needs its own exchange rate.")
            a, b, c = st.columns([1.3, 1.3, 4], vertical_alignment="center")
            if can("reconciliation:approve") and a.button(
                f"Approve ({len(approvable)})",
                type="primary",
                disabled=not approvable or len(foreign) > 1 or (bool(foreign) and rate is None),
                width="stretch",
            ):
                confirm(
                    f"Approve {len(approvable)} match(es)? This may record payments and update invoice balances.",
                    lambda: decide("approve", approvable, rate),
                    "Matches approved.",
                    "Approve",
                )
            if b.button(f"Reject ({len(chosen)})", disabled=not chosen, width="stretch"):
                confirm(
                    f"Reject {len(chosen)} proposal(s)? No financial record changes.",
                    lambda: decide("reject", [r["id"] for r in chosen]),
                    "Proposals rejected.",
                    "Reject",
                )
            if not can("reconciliation:approve"):
                c.caption("An administrator must approve matches.")

with manual_tab:
    st.write("Choose an incoming transaction and the invoice it pays. The match then waits for approval.")
    with api_errors():
        pool = []
        for status in ("Unmatched", "Needs Review", "Rejected"):
            pool += [
                t
                for t in api.get("/reconciliation/transactions", status=status, page_size=200)["items"]
                if t["transaction_type"] == "Credit"
            ]
        if not pool:
            empty_state("No open transactions", "Every incoming transaction already has a match.")
        else:
            tx = st.selectbox(
                "Transaction",
                pool,
                format_func=lambda t: (
                    f"{t['external_id']} - {t['transaction_date']} - "
                    f"{money(t['amount'], t['currency'])} - {t['customer_name'] or t['description']}"
                ),
            )
            candidates = []
            for status in ("Overdue", "Pending", "Partially Paid"):
                candidates += api.get("/invoices", status=status, page_size=200)["items"]
            candidates = [
                i for i in candidates if i["currency"] == tx["currency"] and float(i["balance"]) >= float(tx["amount"])
            ]
            if not candidates:
                st.info("No open invoice has a balance large enough for this transaction.")
            else:
                invoice = st.selectbox(
                    "Invoice",
                    candidates,
                    format_func=lambda i: (
                        f"{i['invoice_number']} - {i['customer_name']} - {money(i['balance'], i['currency'])} due"
                    ),
                )
                if st.button("Propose this match", type="primary"):
                    body = {"bank_transaction_id": tx["id"], "invoice_id": invoice["id"]}
                    run_action(
                        lambda: api.post("/reconciliation/match", body), "Match proposed. It now awaits approval."
                    )

    with api_errors():
        rejected = api.get("/reconciliation/transactions", status="Rejected", page_size=200)["items"]
        if rejected:
            st.divider()
            st.markdown("**Rejected transactions**")
            st.caption(
                "Reopen one to analyse it again. A transaction you said is not a duplicate is not flagged again."
            )
            again = st.selectbox(
                "Rejected transaction",
                rejected,
                format_func=lambda t: (
                    f"{t['external_id']} - {t['transaction_date']} - {t['transaction_type']} "
                    f"{money(t['amount'], t['currency'])} - {t['customer_name'] or t['description']}"
                ),
            )
            if st.button("Reopen", icon=":material/undo:"):
                run_action(
                    lambda: api.post(f"/reconciliation/transactions/{again['id']}/reopen"),
                    "Reopened. Run the analysis to get a new proposal.",
                )

with history_tab:
    status = st.selectbox("Status", ["All", "Matched", "Rejected", "Suggested", "Needs Review", "Duplicate"])
    with api_errors():
        data = api.get(
            "/reconciliation/history",
            status=None if status == "All" else status,
            page=current_page("recon_page", status),
            page_size=25,
        )
        if data["items"]:
            data_table(
                [flatten(r) for r in data["items"]],
                {**RECORD_COLUMNS, "reviewed_at": "Decided"},
                money=["amount"],
                dates=["date", "reviewed_at"],
                status="status",
                key="recon_history",
            )
            pager(data, "recon_page")
        else:
            empty_state("No records", "Decisions appear here.")

with check_tab, api_errors():
    with st.columns([2, 5])[0]:
        dates = optional_dates("Compare between", "tie_out_dates")
    check = api.get("/reconciliation/tie-out", **dates)
    if not check["start_date"]:
        empty_state("No bank statement yet", "Import a statement to compare it with your records.")
    else:
        st.caption(
            f"Comparing {nice_date(check['start_date'])} to {nice_date(check['end_date'])}. Without a chosen range these "
            "are the dates your imported statements cover. Cash is left out, and nothing is changed."
        )
        if not check["currencies"]:
            st.success(
                "Everything in these dates is explained: each bank line has a record and each record a bank line."
            )
        for item in check["currencies"]:
            code = item["currency"]

            def amounts(side: str, item: dict = item, code: str = code) -> str:
                return f"in {money(item[f'{side}_in'], code)}, out {money(item[f'{side}_out'], code)}"

            kpi_cards(
                [
                    {
                        "label": f"Bank lines with no record ({code})",
                        "value": str(item["bank_count"]),
                        "note": amounts("bank"),
                    },
                    {
                        "label": f"Records not seen at the bank ({code})",
                        "value": str(item["books_count"]),
                        "note": amounts("books"),
                    },
                    {
                        "label": f"Unexplained difference ({code})",
                        "value": money(item["difference"], code),
                        "note": difference_note(num(item["difference"])),
                        "tone": "bad" if num(item["difference"]) else "good",
                    },
                ]
            )
        columns = {
            "date": "Date",
            "type": "Type",
            "reference": "Reference",
            "party": "Party",
            "detail": "Detail",
            "currency": "Currency",
            "amount": "Amount",
            "age_days": "Age (days)",
        }
        for title, rows, key in (
            ("In the bank, not in your records", check["bank_only"], "tie_bank"),
            ("In your records, not at the bank", check["books_only"], "tie_books"),
        ):
            if rows:
                st.markdown(f"**{title}**")
                data_table(rows, columns, money=["amount"], dates=["date"], key=key)
        export_buttons("/reconciliation/tie-out/export", "books-and-bank", ("xlsx", "csv", "pdf"), **dates)
