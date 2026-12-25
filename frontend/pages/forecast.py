"""Cash flow forecast."""

import streamlit as st

from frontend.components import charts
from frontend.components.ui import api_errors, data_table, kpi_cards, page_header
from frontend.services import api_client as api
from frontend.utils.formatting import base_currency, compact_money, money, nice_date, num

PRESETS = {
    "Choose my own values": {},
    "Expenses rise by 20%": {"expense": 20.0},
    "Revenue falls by 15%": {"revenue": -15.0},
    "Customers pay 30 days later": {"delay": 30},
    "All overdue invoices are collected": {"overdue": True},
    "Monthly expenses drop by 5,000": {"fixed": -5000.0},
}


def apply_preset() -> None:
    """Fill the inputs; runs before the page is drawn again."""
    values = {"expense": 0.0, "revenue": 0.0, "delay": 0, "overdue": False, "fixed": 0.0}
    for key, value in (values | PRESETS[st.session_state["sim_preset"]]).items():
        st.session_state[f"sim_{key}"] = value


page_header("Cash Flow Forecast", "Explainable projection from open invoices, sales history and expenses.")
forecast_tab, scenario_tab = st.tabs(["Forecast", "What-if scenario"])
with forecast_tab:
    horizon = st.segmented_control("Horizon", [7, 30, 60, 90], default=30, format_func=lambda d: f"{d} days") or 30
    with api_errors():
        with st.spinner("Calculating the forecast ..."):
            data = api.post("/ai/forecast", {"horizon_days": horizon})
        last = data["milestones"][-1]
        kpi_cards(
            [
                {"label": "Cash today", "value": compact_money(data["opening_balance"])},
                {
                    "label": f"Expected in {horizon} days",
                    "value": compact_money(last["projected_balance"]),
                    "tone": "good" if num(last["projected_balance"]) >= num(data["low_cash_threshold"]) else "bad",
                },
                {"label": "Expected inflow", "value": compact_money(last["expected_inflow"])},
                {"label": "Expected outflow", "value": compact_money(last["expected_outflow"])},
            ]
        )
        if data["shortage_date"]:
            st.warning(f"The balance may fall below your low cash threshold around {nice_date(data['shortage_date'])}.")
        charts.show(
            charts.forecast(data["series"], "Projected cash balance", num(data["low_cash_threshold"])), "forecast"
        )
        data_table(
            data["milestones"],
            {
                "days": "Days",
                "date": "Date",
                "scheduled_receivables": "From open invoices",
                "new_sales_collections": "From new sales",
                "expected_outflow": "Outflow",
                "projected_balance": "Expected balance",
                "low": "Low case",
                "high": "High case",
            },
            money=[
                "scheduled_receivables",
                "new_sales_collections",
                "expected_outflow",
                "projected_balance",
                "low",
                "high",
            ],
            dates=["date"],
            key="milestones",
        )
        a, b = st.columns(2)
        a.markdown("**Assumptions**\n\n" + "\n".join(f"- {x}" for x in data["assumptions"]).replace("$", "\\$"))
        b.markdown("**Limitations**\n\n" + "\n".join(f"- {x}" for x in data["limitations"]).replace("$", "\\$"))

with scenario_tab:
    st.write("Change one or more assumptions to compare them with the current forecast. Your records never change.")
    st.selectbox("Start from", list(PRESETS), key="sim_preset", on_change=apply_preset)
    a, b, c = st.columns(3)
    expense = a.number_input("Expenses change (%)", value=0.0, step=5.0, key="sim_expense")
    revenue = b.number_input("New sales change (%)", value=0.0, step=5.0, key="sim_revenue")
    fixed = c.number_input(
        f"Monthly expenses change ({base_currency()})",
        value=0.0,
        step=500.0,
        key="sim_fixed",
        help="Use a negative number for savings.",
    )
    a, b, c = st.columns(3, vertical_alignment="bottom")
    delay = a.number_input("Customers pay later by (days)", value=0, step=5, key="sim_delay")
    days = b.selectbox("Period", [30, 60, 90], index=2, format_func=lambda d: f"{d} days", key="sim_days")
    overdue = c.checkbox("Collect all overdue invoices", key="sim_overdue")
    if not any((expense, revenue, fixed, delay, overdue)):
        st.info("Pick an example above or change a value to see the effect.", icon=":material/tune:")
    else:
        with api_errors():
            with st.spinner("Simulating ..."):
                result = api.post(
                    "/ai/scenario",
                    {
                        "horizon_days": days,
                        "expense_change_pct": f"{expense:.2f}",
                        "revenue_change_pct": f"{revenue:.2f}",
                        "monthly_expense_change": f"{fixed:.2f}",
                        "payment_delay_days": delay,
                        "collect_overdue": overdue,
                    },
                )
            end = result["comparison"][-1]
            impact = num(result["cash_impact"])
            kpi_cards(
                [
                    {"label": f"Current forecast, {days} days", "value": compact_money(end["current"])},
                    {"label": "With your changes", "value": compact_money(end["scenario"])},
                    {
                        "label": "Cash impact",
                        "value": compact_money(impact),
                        "full": money(impact),
                        "tone": "bad" if impact < 0 else "good" if impact else "",
                    },
                ]
            )
            st.markdown(("**Simulated:** " + "; ".join(result["changes"])).replace("$", "\\$"))
            shortage = result["scenario"]["shortage_date"]
            if shortage and not result["current"]["shortage_date"]:
                st.warning(f"With these changes cash falls below your low cash threshold around {nice_date(shortage)}.")
            charts.show(
                charts.two_lines(
                    result["series"],
                    "date",
                    {"current": "Current forecast", "scenario": "With your changes"},
                    "Cash balance compared",
                ),
                "scenario",
            )
            data_table(
                result["comparison"],
                {"metric": "Measure", "current": "Current", "scenario": "With changes", "difference": "Difference"},
                money=["current", "scenario", "difference"],
                key="scenario_table",
            )
            st.markdown("**Assumptions**\n\n" + "\n".join(f"- {x}" for x in result["assumptions"]).replace("$", "\\$"))
            st.caption(result["notice"])
