"""Login state and permission helpers."""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import UTC, datetime

import streamlit as st

from frontend.services import api_client as api

COOKIE = "finops_resume"


def is_signed_in() -> bool:
    """Whether a token is present; the backend decides whether it is valid."""
    return "token" in st.session_state


def can(permission: str) -> bool:
    """UI hint only. The backend enforces every permission again."""
    return permission in st.session_state.get("user", {}).get("permissions", [])


def sign_in(email: str, password: str) -> None:
    """Exchange credentials for a token and keep it in this browser session."""
    data = api.send(None, "POST", "/auth/login", json={"email": email, "password": password}).json()
    _keep(data)


def _keep(data: dict) -> None:
    st.session_state["token"] = data["access_token"]
    st.session_state["user"] = data["user"]
    if data.get("resume_token"):
        st.session_state["resume_token"] = data["resume_token"]
        expires = datetime.fromisoformat(data["resume_expires_at"]).replace(tzinfo=UTC)
        st.session_state["cookie"] = (data["resume_token"], int((expires - datetime.now(UTC)).total_seconds()))


def resume() -> None:
    """After a page refresh, restore the sign-in from the cookie (once per connection)."""
    if is_signed_in() or st.session_state.get("resume_tried"):
        return
    st.session_state["resume_tried"] = True
    if token := st.context.cookies.get(COOKIE):
        # A used, expired or revoked token simply leads to the sign-in page.
        with suppress(api.ApiError):
            _keep(api.send(None, "POST", "/auth/resume", json={"resume_token": token}).json())


def renew() -> bool:
    """Replace an expired access token, within the same limit as a page refresh."""
    token = st.session_state.get("resume_token")
    if not token:
        return False
    try:
        _keep(api.send(None, "POST", "/auth/resume", json={"resume_token": token}).json())
    except api.ApiError:
        return False
    return True


def write_cookie() -> None:
    """Send a pending cookie change to the browser.

    Streamlit cannot set response cookies, so a script does it. That rules out
    HttpOnly; the token is therefore single-use, short-lived and revocable.
    """
    pending = st.session_state.pop("cookie", None)
    if pending is None:
        return
    value, max_age = pending
    if not re.fullmatch(r"[A-Za-z0-9_-]*", value):
        return
    st.html(
        f"<script>document.cookie='{COOKIE}={value}; Path=/; Max-Age={int(max_age)}; SameSite=Strict'"
        "+(location.protocol==='https:'?'; Secure':'')</script>",
        unsafe_allow_javascript=True,
    )


def hide_password_values() -> None:
    """Keep typed passwords out of the page's HTML.

    Streamlit's inputs copy what you type into the ``value`` attribute, which the
    Elements view of the developer tools displays. This removes that copy. The
    browser still holds the value, as it does for every password field.
    """
    st.html(
        """<script>
        if (!window.finopsMask) {
          const strip = () => document.querySelectorAll('input[type=password][value]').forEach((field) => {
            const typed = field.value;
            field.removeAttribute('value');
            if (field.value !== typed) field.value = typed;
          });
          window.finopsMask = new MutationObserver(strip);
          window.finopsMask.observe(document.documentElement,
            {subtree: true, childList: true, attributes: true, attributeFilter: ['value', 'type']});
          strip();
        }
        </script>""",
        unsafe_allow_javascript=True,
    )


def sign_out() -> None:
    """Revoke the token on the server and forget everything locally."""
    # The token may be expired or the server unreachable: local sign-out still applies.
    with suppress(api.ApiError):
        api.request("POST", "/auth/logout")  # renews first, so an expired tab still revokes
    st.session_state.clear()
    st.session_state["login_notice"] = "You have been signed out."
    st.session_state["resume_tried"] = True
    st.session_state["cookie"] = ("", 0)


def flash(message: str) -> None:
    """Show a success toast after the next rerun."""
    st.session_state["flash"] = message


def show_flash() -> None:
    """Display a pending toast."""
    if message := st.session_state.pop("flash", None):
        st.toast(message, icon=":material/check_circle:")
