"""Streamlit entry point: page setup, authentication gate and navigation."""

from __future__ import annotations

import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st

from frontend.components.ui import api_errors, load_css
from frontend.utils.session import hide_password_values, is_signed_in, resume, show_flash, sign_out, write_cookie

st.set_page_config(page_title="FinOps AI", page_icon=":material/account_balance:", layout="wide")
load_css()

# (file, title, icon, permission or None)
PAGES = (
    ("dashboard", "Dashboard", "dashboard", "dashboard:read"),
    ("customers", "Customers", "groups", "customer:read"),
    ("invoices", "Invoices", "receipt_long", "invoice:read"),
    ("payments", "Payments", "payments", "payment:read"),
    ("collections", "Collections", "priority_high", "invoice:read"),
    ("expenses", "Expenses", "shopping_cart", "expense:read"),
    ("reconciliation", "Bank Reconciliation", "account_balance", "reconciliation:read"),
    ("assistant", "AI Assistant", "smart_toy", "ai:use"),
    ("approvals", "Approval Center", "fact_check", "reconciliation:read"),
    ("forecast", "Cash Flow Forecast", "trending_up", "report:read"),
    ("reports", "Reports", "description", "report:read"),
    ("users", "User Management", "manage_accounts", "user:manage"),
    ("audit", "Audit Logs", "policy", "audit:read"),
    ("settings", "Settings", "settings", None),
)


def logout_page() -> None:
    """Navigation entry that signs the user out."""
    sign_out()
    st.rerun()


resume()
write_cookie()
hide_password_values()
if not is_signed_in():
    st.navigation([st.Page("pages/login.py", title="Sign in")], position="hidden").run()
    st.stop()

st.logo(str(Path(__file__).parent / "assets" / "logo.svg"), size="large")
user = st.session_state["user"]
pages = [
    st.Page(f"pages/{name}.py", title=title, icon=f":material/{icon}:", default=name == "dashboard")
    for name, title, icon, permission in PAGES
    if permission is None or permission in user["permissions"]
]
pages.append(st.Page(logout_page, title="Logout", icon=":material/logout:", url_path="logout"))
selected = st.navigation(pages, expanded=True)
with st.sidebar:
    st.markdown(
        '<div class="brand-sub">Intelligent Financial Operations Platform</div>'
        f'<div class="side-user"><b>{escape(user["full_name"])}</b><br>{escape(user["role"].title())}<br>'
        f"<small>{escape(user['organization_name'])}</small></div>",
        unsafe_allow_html=True,
    )
show_flash()
with api_errors():  # for example when the backend stops while a page loads
    selected.run()
write_cookie()  # a sign-in renewed while the page ran
