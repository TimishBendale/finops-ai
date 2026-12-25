"""Shared filter widgets."""

from __future__ import annotations

from datetime import date, timedelta

import streamlit as st

PERIODS = {
    "Last 12 months": "last_12_months",
    "Today": "today",
    "Last 7 days": "last_7_days",
    "Last 30 days": "last_30_days",
    "Current month": "current_month",
    "Previous month": "previous_month",
    "Current quarter": "current_quarter",
    "Previous quarter": "previous_quarter",
    "Current financial year": "current_financial_year",
    "Custom date range": "custom",
}


def period_filter(key: str, default: str = "Last 12 months") -> dict[str, str] | None:
    """Period selector. Returns query parameters, or ``None`` until a custom range is complete."""
    left, right = st.columns([1, 1], vertical_alignment="bottom")
    label = left.selectbox("Period", list(PERIODS), index=list(PERIODS).index(default), key=f"{key}_period")
    if label != "Custom date range":
        return {"period": PERIODS[label]}
    chosen = right.date_input(
        "From and to", (date.today() - timedelta(days=30), date.today()), key=f"{key}_dates", format="YYYY-MM-DD"
    )
    if len(chosen) != 2:
        st.info("Select an end date to continue.")
        return None
    return {"period": "custom", "start_date": chosen[0].isoformat(), "end_date": chosen[1].isoformat()}


def optional_dates(label: str, key: str) -> dict[str, str]:
    """Optional date range for list pages."""
    chosen = st.date_input(label, (), key=key, format="YYYY-MM-DD")
    if len(chosen) == 2:
        return {"start_date": chosen[0].isoformat(), "end_date": chosen[1].isoformat()}
    return {}
