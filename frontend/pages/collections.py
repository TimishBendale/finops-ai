"""Collection priorities and customer payment behaviour."""

import streamlit as st

from frontend.components.ui import api_errors, data_table, empty_state, kpi_cards, page_header
from frontend.services import api_client as api
from frontend.utils.formatting import compact_money, num

page_header("Collections", "Which invoices to chase first, and how each customer usually pays.")
with api_errors():
    with st.spinner("Ranking overdue invoices ..."):
        ranking = api.get("/collections/priorities")
        behaviour = api.get("/collections/behaviour")
    high = [r for r in ranking["invoices"] if r["priority"] == "High"]
    kpi_cards(
        [
            {
                "label": "Overdue",
                "value": compact_money(ranking["total_overdue"]),
                "note": f"{ranking['count']} invoices",
                "tone": "bad" if num(ranking["total_overdue"]) else "",
            },
            {
                "label": "High priority",
                "value": compact_money(sum(num(r["balance"]) for r in high)),
                "note": f"{len(high)} invoices",
            },
            {
                "label": "Consistently late customers",
                "value": str(behaviour["consistently_late"]),
                "note": f"With at least {behaviour['minimum_history']} fully paid invoices",
            },
        ]
    )
    first_tab, behaviour_tab = st.tabs(["Collect first", "Payment behaviour"])
    with first_tab:
        if not ranking["invoices"]:
            empty_state("Nothing is overdue", "Overdue invoices are ranked here.")
        else:
            st.caption(ranking["method"])
            picked = data_table(
                ranking["invoices"],
                {
                    "score": "Score",
                    "priority": "Priority",
                    "invoice_number": "Invoice",
                    "customer": "Customer",
                    "balance": "Balance",
                    "days_overdue": "Days overdue",
                    "suggested_action": "Suggested action",
                },
                money=["balance"],
                status="priority",
                selectable=True,
                key="priorities",
            )
            if not picked:
                st.info("Select a row to see why, and to draft a reminder.", icon=":material/touch_app:")
            else:
                row = ranking["invoices"][picked[0]]
                with st.container(border=True):
                    st.markdown(
                        f"**{row['invoice_number']}, {row['customer']}: {row['score']} points**".replace("$", "\\$")
                    )
                    st.text("\n".join(f"- {reason}" for reason in row["reasons"]))
                    if st.toggle("Draft a reminder", key=f"draft-{row['invoice_id']}"):
                        draft = api.get(f"/collections/reminders/{row['customer_id']}")
                        st.caption("A draft to copy. FinOps AI does not send messages.")
                        st.code(f"Subject: {draft['subject']}\n\n{draft['body']}", language=None, wrap_lines=True)
    with behaviour_tab:
        if not behaviour["customers"]:
            empty_state("No payments yet", "Behaviour is worked out from fully paid invoices.")
        else:
            data_table(
                behaviour["customers"],
                {
                    "customer": "Customer",
                    "pattern": "Pattern",
                    "average_delay_days": "Average delay (days)",
                    "variation_days": "Variation (days)",
                    "on_time_pct": "On time %",
                    "settled_invoices": "Paid invoices",
                    "trend": "Trend",
                    "last_payment": "Last payment",
                },
                dates=["last_payment"],
                status="pattern",
                key="behaviour",
            )
            st.caption(
                "Delay is the date of the last payment minus the due date, so a negative number means paid early. "
                "Consistently late: 60% or more of the invoices were paid late. Reliable: 20% or fewer."
            )
