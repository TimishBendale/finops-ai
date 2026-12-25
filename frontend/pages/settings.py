"""Profile, password, sessions, notifications and organization settings."""

import streamlit as st

from frontend.components.ui import api_errors, confirm, empty_state, page_header, run_action
from frontend.services import api_client as api
from frontend.utils.formatting import CURRENCIES, nice_date, num
from frontend.utils.session import can

MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


WEIGHTS = {
    "collection_rate": "Collection rate",
    "overdue_ratio": "Overdue share",
    "cash_flow_stability": "Cash flow",
    "expense_trend": "Expenses",
    "customer_concentration": "Customer mix",
}


def save_profile(name: str) -> None:
    """Persist the name and refresh the cached profile."""
    st.session_state["user"] = api.put("/auth/me", {"full_name": name})


def save_organization(body: dict) -> None:
    """Persist settings and refresh the currency used for formatting."""
    api.put("/settings", body)
    st.session_state["user"] = api.get("/auth/me")


page_header("Settings", "Your account and your organization.")
profile_tab, organization_tab, notifications_tab = st.tabs(["My account", "Organization", "Notifications"])
with profile_tab:
    user = st.session_state["user"]
    left, right = st.columns(2, gap="large")
    with left:
        with st.form("profile"):
            st.markdown("**Profile**")
            name = st.text_input("Full name", user["full_name"])
            st.text_input("Email", user["email"], disabled=True)
            st.text_input("Role", user["role"].title(), disabled=True)
            if st.form_submit_button("Save profile"):
                run_action(lambda: save_profile(name), "Profile updated.")
        with api_errors():
            sessions = api.get("/auth/sessions")
            st.markdown(f"**Active sessions: {len(sessions)}**")
            for s in sessions:
                st.text(
                    f"Signed in {nice_date(s['created_at'])}, expires {nice_date(s['expires_at'])}"
                    + (" (this session)" if s["is_current"] else "")
                )
            if len(sessions) > 1 and st.button("Sign out other sessions"):
                run_action(lambda: api.post("/auth/sessions/revoke-others"), "Other sessions were signed out.")
    with right, st.form("password", clear_on_submit=True):
        st.markdown("**Change password**")
        current = st.text_input("Current password", type="password")
        new = st.text_input(
            "New password", type="password", help="At least 10 characters with upper case, lower case and a digit."
        )
        repeat = st.text_input("Repeat new password", type="password")
        if st.form_submit_button("Change password"):
            if new != repeat:
                st.error("The new passwords do not match.")
            else:
                body = {"current_password": current, "new_password": new}
                run_action(lambda: api.post("/auth/change-password", body), "Password changed.")
with organization_tab, api_errors():
    settings = api.get("/settings")
    admin = can("settings:manage")
    if not admin:
        st.caption("Only administrators can change these settings.")
    with st.form("organization"):
        st.markdown(f"**{settings['organization_name']}**")
        a, b = st.columns(2)
        currencies = list(CURRENCIES)
        if settings["currency_code"] not in currencies:
            currencies.append(settings["currency_code"])
        body = {
            "currency_code": a.selectbox(
                "Base currency",
                currencies,
                currencies.index(settings["currency_code"]),
                disabled=not admin or settings["currency_locked"],
                help="Currency of all totals. Invoices and expenses may each use another one.",
            ),
            "contact_email": b.text_input("Billing email", settings["contact_email"], disabled=not admin) or None,
            "address": st.text_input("Address on invoices", settings["address"], disabled=not admin),
        }
        if settings["currency_locked"]:
            st.caption(
                "The base currency is locked because invoices, expenses or bank transactions are stored in it. "
                "Pick another currency on an individual invoice or expense instead."
            )
        a, b, c = st.columns(3)
        body |= {
            "default_tax_rate": f"{a.number_input('Default tax %', value=num(settings['default_tax_rate']), disabled=not admin):.2f}",
            "default_payment_terms_days": b.number_input(
                "Default terms (days)", value=settings["default_payment_terms_days"], disabled=not admin
            ),
            "fiscal_year_start_month": MONTHS.index(
                c.selectbox(
                    "Financial year starts in", MONTHS, settings["fiscal_year_start_month"] - 1, disabled=not admin
                )
            )
            + 1,
        }
        a, b = st.columns(2)
        opening = a.number_input(
            "Opening cash balance",
            value=num(settings["opening_cash_balance"]),
            step=1000.0,
            disabled=not admin,
            help="Cash held before the first recorded payment or expense.",
        )
        threshold = b.number_input(
            "Low cash threshold",
            value=num(settings["low_cash_threshold"]),
            step=1000.0,
            disabled=not admin,
            help="The forecast warns below this balance.",
        )
        body |= {"opening_cash_balance": f"{opening:.2f}", "low_cash_threshold": f"{threshold:.2f}"}
        with st.expander("Financial health score weights"):
            st.caption("Importance of each factor of the score on the Dashboard. Only the proportions matter.")
            weights = {
                key: column.number_input(
                    label, value=settings["health_weights"][key], disabled=not admin, key=f"weight_{key}"
                )
                for column, (key, label) in zip(st.columns(len(WEIGHTS)), WEIGHTS.items(), strict=True)
            }
        body["health_weights"] = weights
        body["payment_instructions"] = st.text_area(
            "Payment instructions on invoices",
            settings["payment_instructions"],
            disabled=not admin,
            max_chars=600,
            help="Bank name and account, or how else to pay. Printed on unpaid invoices with a fraud warning.",
        )
        body["require_second_approver"] = st.checkbox(
            "Require a second person to approve bank matches",
            settings["require_second_approver"],
            disabled=not admin,
            help="Whoever proposes a match cannot approve it. Someone else must analyse or approve.",
        )
        if st.form_submit_button("Save settings", type="primary", disabled=not admin):
            run_action(lambda: save_organization(body), "Settings saved.")
    if admin:
        st.markdown("**Invite code** - people who register with this code join as viewers.")
        st.code(settings["invite_code"], language=None)
        if st.button("Create a new code"):
            confirm(
                "The current code stops working immediately.",
                lambda: api.post("/settings/invite-code"),
                "New invite code created.",
            )
with notifications_tab, api_errors():
    notes = api.get("/notifications")
    if any(not n["is_read"] for n in notes) and can("invoice:write") and st.button("Mark all as read"):
        run_action(lambda: api.post("/notifications/read"), "Notifications marked as read.")
    for note in notes:
        with st.container(border=True):
            st.text(
                f"{'' if note['is_read'] else '● '}{note['title']} - {nice_date(note['created_at'])}\n{note['message']}"
            )
    if not notes:
        empty_state("No notifications", "Important events appear here.")
