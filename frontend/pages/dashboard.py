"""Financial dashboard."""

from datetime import datetime

import streamlit as st

from frontend.components import charts
from frontend.components.filters import period_filter
from frontend.components.ui import api_errors, badge, data_table, empty_state, kpi_cards, page_header
from frontend.services import api_client as api
from frontend.utils.constants import REFRESH_SECONDS
from frontend.utils.formatting import compact_money, money, nice_date, num


def health_panel(health: dict) -> None:
    """Application-defined score with the evidence behind every factor."""
    with st.container(border=True, key="card-health"):
        title, text = st.columns([1, 3], vertical_alignment="center")
        score = "-" if health["score"] is None else health["score"]
        title.metric("Financial health score", f"{score} / 100", help=health["disclaimer"])
        title.markdown(badge(health["grade"]), unsafe_allow_html=True)
        if health["suggestions"]:
            text.markdown("**Suggestions**\n\n" + "\n".join(f"- {s}" for s in health["suggestions"]))
        elif health["score"] is None:
            text.write("Add invoices, payments and expenses to calculate the score.")
        else:
            text.write("No factor needs attention.")
        with st.expander("How the score is calculated"):
            data_table(
                health["factors"],
                {
                    "label": "Factor",
                    "value": "Value %",
                    "score": "Score",
                    "effective_weight": "Weight %",
                    "contribution": "Points",
                    "scale": "Scale",
                    "evidence": "Evidence",
                },
                wide="evidence",
                key="health_factors",
            )
            st.caption(
                f"{health['disclaimer']} It describes today and does not depend on the period. Factors without "
                "enough data are left out. Administrators can change the weights in Settings."
            )


@st.fragment(run_every=REFRESH_SECONDS)
def headline(params: dict) -> None:
    """Key figures. They re-read the records by themselves, so a payment made elsewhere shows up."""
    with api_errors():
        kpi = api.get("/dashboard/summary", **params)

        def change(key: str) -> float | None:
            """Percentage change, or ``None`` when there is no base."""
            before = kpi["previous"]
            if not before["is_comparable"]:
                return None  # records do not reach back far enough for a fair comparison
            previous = num(before[key])
            return (num(kpi[key]) - previous) / abs(previous) * 100 if previous else None

        st.caption(
            f"{nice_date(kpi['start_date'])} to {nice_date(kpi['end_date'])}. "
            "Outstanding, overdue and active customers are always as of today."
        )
        if num(kpi["exchange_gain_loss"]):
            gain = num(kpi["exchange_gain_loss"]) > 0
            st.caption(
                f"Exchange {'gain' if gain else 'loss'} on payments in this period: "
                f"{money(abs(num(kpi['exchange_gain_loss'])))}".replace("$", "\\$")
            )

        def card(label, key, **extra):
            return {"label": label, "value": compact_money(kpi[key]), "full": money(kpi[key]), **extra}

        kpi_cards(
            [
                card(
                    "Total invoiced",
                    "total_invoiced",
                    note="Excludes drafts and cancelled",
                    delta=change("total_invoiced"),
                ),
                card(
                    "Payments received",
                    "total_received",
                    tone="good",
                    note="Completed payments",
                    delta=change("total_received"),
                ),
                card("Outstanding balance", "outstanding_balance", note=f"{kpi['open_invoices']} open invoices"),
                card(
                    "Overdue amount",
                    "overdue_amount",
                    tone="bad" if num(kpi["overdue_amount"]) else "",
                    note=f"{kpi['overdue_invoices']} overdue invoices",
                ),
                card(
                    "Total expenses",
                    "total_expenses",
                    lower_is_better=True,
                    note="Spent in the period",
                    delta=change("total_expenses"),
                ),
                card(
                    "Net cash flow",
                    "net_cash_flow",
                    tone="good" if num(kpi["net_cash_flow"]) >= 0 else "bad",
                    note="Payments received minus expenses",
                ),
                {
                    "label": "Collection rate",
                    "value": f"{num(kpi['collection_rate']):.1f}%",
                    "note": "Paid share of invoices issued in the period",
                },
                {"label": "Active customers", "value": str(kpi["active_customers"]), "note": "As of today"},
            ]
        )
        st.caption(f"Updated {datetime.now():%H:%M:%S}. These cards refresh every {REFRESH_SECONDS} seconds.")


page_header("Dashboard", "Live view of receivables, cash and spending.")
params = period_filter("dashboard")
if params:
    with api_errors():
        with st.spinner("Loading figures ..."):
            months = api.get("/dashboard/cash-flow", **params)["months"]
            data = api.get("/dashboard/analytics", **params)
        headline(params)
        health_panel(api.get("/dashboard/health"))
        a, b = st.columns(2)
        with a:
            charts.show(charts.line(months, "month", "invoiced", "Invoiced revenue by month"), "revenue")
            charts.show(
                charts.grouped_bars(
                    months, "month", {"inflow": "Income received", "outflow": "Expenses"}, "Income versus expenses"
                ),
                "income",
            )
            charts.show(
                charts.horizontal_bars(
                    data["customer_outstanding"], "customer", "outstanding", "Outstanding balance by customer"
                ),
                "outstanding",
            )
            charts.show(
                charts.horizontal_bars(data["payment_methods"], "method", "amount", "Payments by method", charts.TEAL),
                "methods",
            )
        with b:
            charts.show(charts.status_donut(data["status_distribution"], "Invoices by status"), "status")
            charts.show(charts.net_bars(months, "Net cash flow by month"), "net")
            charts.show(charts.aging_bars(data["aging"], "Receivables by days overdue"), "aging")
            charts.show(
                charts.horizontal_bars(
                    data["top_customers"], "customer", "invoiced", "Top five customers by invoiced amount"
                ),
                "top",
            )
        st.subheader("Recent transactions", anchor=False)
        if data["recent_transactions"]:
            data_table(
                data["recent_transactions"],
                {"date": "Date", "type": "Type", "party": "Party", "reference": "Reference", "amount": "Amount"},
                money=["amount"],
                dates=["date"],
                key="recent",
            )
        else:
            empty_state("No transactions", "Nothing was received or spent in this period.")
        with st.expander("View chart data as tables"):
            data_table(
                months,
                {"month": "Month", "invoiced": "Invoiced", "inflow": "Received", "outflow": "Expenses", "net": "Net"},
                money=["invoiced", "inflow", "outflow", "net"],
                key="t-months",
            )
            data_table(
                data["status_distribution"],
                {"status": "Status", "count": "Invoices", "amount": "Amount"},
                money=["amount"],
                status="status",
                key="t-status",
            )
            data_table(
                data["aging"],
                {"bucket": "Age", "count": "Invoices", "amount": "Balance"},
                money=["amount"],
                key="t-aging",
            )
