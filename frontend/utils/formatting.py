"""Display formatting."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

import streamlit as st

SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}


CURRENCIES = ("USD", "EUR", "GBP", "INR", "CAD", "AUD")


def base_currency() -> str:
    """Currency of every total."""
    return st.session_state.get("user", {}).get("currency_code", "USD")


def currency_symbol(currency: str | None = None) -> str:
    """Symbol of ``currency``, by default the organization's."""
    code = currency or base_currency()
    return SYMBOLS.get(code, f"{code} ")


def num(value: Any) -> float:
    """API amounts arrive as strings; charts and tables need numbers."""
    return float(value or 0)


def money(value: Any, currency: str | None = None) -> str:
    """Full amount, e.g. ``$1,234.50``."""
    amount = num(value)
    return f"{'-' if amount < 0 else ''}{currency_symbol(currency)}{abs(amount):,.2f}"


def compact_money(value: Any) -> str:
    """Short amount for KPI cards, e.g. ``$1.23M``."""
    amount = num(value)
    sign, size = ("-" if amount < 0 else ""), abs(amount)
    if size >= 1_000_000:
        text = f"{size / 1_000_000:,.2f}M"
    elif size >= 100_000:
        text = f"{size / 1_000:,.1f}K"
    else:
        text = f"{size:,.2f}"
    return f"{sign}{currency_symbol()}{text}"


def nice_date(value: Any) -> str:
    """``2026-01-05`` or an ISO timestamp as ``05 Jan 2026``."""
    if not value:
        return "-"
    parsed = datetime.fromisoformat(str(value)) if "T" in str(value) else date.fromisoformat(str(value))
    return f"{parsed:%d %b %Y, %H:%M} UTC" if isinstance(parsed, datetime) else f"{parsed:%d %b %Y}"


def safe_markdown(text: str) -> str:
    """Prepare assistant text for ``st.markdown``.

    Dollar signs would start LaTeX, and links or images could come from
    untrusted record text, so both are neutralised outside code blocks.
    """
    parts = re.split(r"(```.*?```)", text, flags=re.DOTALL)
    for index in range(0, len(parts), 2):
        parts[index] = parts[index].replace("](", "]\\(").replace("$", "\\$")
    return "".join(parts)
