"""Sign-in and registration."""

import streamlit as st

from frontend.components.ui import api_errors
from frontend.services import api_client as api
from frontend.utils.session import sign_in

left, right = st.columns([1.1, 1], gap="large")
left.markdown(
    """<div class="login-hero"><h1>FinOps AI</h1><p>Intelligent Financial Operations Platform</p>
<ul><li>Invoices, payments and expenses in one place</li><li>Bank reconciliation with explained matches</li>
<li>Cash forecasts with visible assumptions</li><li>AI agents that answer from your own records</li></ul></div>""",
    unsafe_allow_html=True,
)
with right:
    if notice := st.session_state.pop("login_notice", None):
        st.info(notice)
    login_tab, register_tab = st.tabs(["Sign in", "Create account"])
    with login_tab, st.form("login"):
        email = st.text_input("Email", autocomplete="username")
        password = st.text_input("Password", type="password", autocomplete="current-password")
        if st.form_submit_button("Sign in", type="primary", width="stretch"):
            if not (email and password):
                st.error("Enter your email and password.")
            else:
                with api_errors():
                    with st.spinner("Signing in ..."):
                        sign_in(email, password)
                    st.rerun()
    with register_tab, st.form("register"):
        st.caption("New accounts are view-only. Your administrator can find the invite code in Settings.")
        name = st.text_input("Full name")
        new_email = st.text_input("Work email")
        new_password = st.text_input(
            "Choose a password", type="password", help="At least 10 characters with upper case, lower case and a digit."
        )
        code = st.text_input("Invite code")
        if st.form_submit_button("Create account", type="primary", width="stretch"):
            with api_errors():
                body = {"full_name": name, "email": new_email, "password": new_password, "invite_code": code}
                api.send(None, "POST", "/auth/register", json=body)
                st.success("Account created. You can now sign in.")
