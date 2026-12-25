"""REST client. The frontend has no other access to data."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import httpx
import streamlit as st

BASE_URL = os.environ.get("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = httpx.Timeout(120.0, connect=5.0)
# Reading is safe to repeat, so it gives up early and tries once more. Saving never does.
READ_TIMEOUT = httpx.Timeout(20.0, connect=5.0)


class ApiError(Exception):
    """An API failure with a message suitable for display."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@st.cache_resource
def _http() -> httpx.Client:
    """Connection pool shared by all sessions. It holds no credentials."""
    return httpx.Client(base_url=f"{BASE_URL}/api/v1", timeout=TIMEOUT)


def _message(response: httpx.Response) -> str:
    try:
        return response.json().get("message") or "The request failed."
    except ValueError:
        return f"The server answered with status {response.status_code}."


def send(token: str | None, method: str, path: str, **options: Any) -> httpx.Response:
    """Perform a request with an explicit token and map failures to ``ApiError``."""
    headers = dict(options.pop("headers", None) or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if params := options.get("params"):
        options["params"] = {k: v for k, v in params.items() if v not in (None, "")}
    reading = method == "GET" and "timeout" not in options
    if reading:
        options["timeout"] = READ_TIMEOUT
    attempts = 2 if reading else 1
    for attempt in range(1, attempts + 1):
        try:
            response = _http().request(method, path, headers=headers, **options)
            break
        except httpx.TimeoutException as exc:
            if attempt == attempts:
                raise ApiError("The server took too long to answer. Please try again.") from exc
        except httpx.HTTPError as exc:
            if attempt == attempts:
                raise ApiError(f"The FinOps AI backend is not reachable at {BASE_URL}. Is it running?") from exc
    if response.status_code >= 400:
        raise ApiError(_message(response), response.status_code)
    return response


def request(method: str, path: str, **options: Any) -> Any:
    """Request as the signed-in user; returns parsed JSON or ``None``."""
    from frontend.utils.session import renew  # session imports this module

    token = st.session_state.get("token")
    try:
        try:
            response = send(token, method, path, **options)
        except ApiError as exc:
            # A 401 means nothing was done, so the request is safe to repeat after renewing.
            if exc.status != 401 or not token or not renew():
                raise
            response = send(st.session_state["token"], method, path, **options)
    except ApiError as exc:
        if exc.status == 401 and token:
            # Revoked, or past the sign-in deadline: return to the login page with an explanation.
            st.session_state.clear()
            st.session_state["login_notice"] = exc.message
            st.rerun()
        raise
    return response.json() if response.content else None


def get(path: str, **params: Any) -> Any:
    """GET with query parameters."""
    return request("GET", path, params=params)


def post(path: str, body: Any = None, **options: Any) -> Any:
    """POST a JSON body."""
    return request("POST", path, json=body, **options)


def put(path: str, body: Any) -> Any:
    """PUT a JSON body."""
    return request("PUT", path, json=body)


def delete(path: str) -> None:
    """DELETE a resource."""
    request("DELETE", path)


def file_loader(path: str, **params: Any) -> Callable[[], bytes]:
    """Deferred download: the file is generated only when the user clicks.

    The token is captured now because the callable runs outside the script thread.
    """
    token = st.session_state.get("token")
    return lambda: send(token, "GET", path, params=params, timeout=TIMEOUT).content  # large files take longer


@st.cache_data(ttl=20, show_spinner=False)
def _all_customers(_token: str, user_id: int, version: int) -> dict[int, dict[str, Any]]:
    found, page = {}, 1
    while True:
        data = send(_token, "GET", "/customers", params={"page": page, "page_size": 200}).json()
        found |= {c["id"]: c for c in data["items"]}
        if page >= data["pages"]:
            return found
        page += 1


def customers() -> dict[int, dict[str, Any]]:
    """Every customer by id, cached briefly per user."""
    return _all_customers(
        st.session_state["token"], st.session_state["user"]["id"], st.session_state.get("customers_version", 0)
    )


def active_customers() -> dict[int, dict[str, Any]]:
    """Customers that can receive new invoices."""
    return {key: customer for key, customer in customers().items() if customer["status"] == "Active"}


def customer_options() -> dict[int, str]:
    """Names for filters and statements. Inactive customers may still owe money, so they are included."""
    return {
        key: customer["company_name"] + ("" if customer["status"] == "Active" else " (inactive)")
        for key, customer in customers().items()
    }
