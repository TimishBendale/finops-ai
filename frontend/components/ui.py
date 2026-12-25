"""Reusable interface elements."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import contextmanager
from functools import partial, wraps
from html import escape
from pathlib import Path
from typing import Any
from zlib import crc32

import pandas as pd
import streamlit as st

from frontend.services import api_client as api
from frontend.utils.formatting import CURRENCIES, base_currency, num
from frontend.utils.formatting import money as format_money
from frontend.utils.session import flash

STATUS_COLORS = {
    "Paid": "green",
    "Completed": "green",
    "Matched": "green",
    "Active": "green",
    "Approved": "green",
    "Overdue": "red",
    "Voided": "red",
    "Rejected": "red",
    "High": "red",
    "Partially Paid": "amber",
    "Needs Review": "amber",
    "Duplicate": "amber",
    "Medium": "amber",
    "Pending": "blue",
    "Suggested": "blue",
    "New": "blue",
    "Draft": "gray",
    "Cancelled": "gray",
    "Inactive": "gray",
    "Unmatched": "gray",
    "Expired": "gray",
    "Failed": "red",
    "Low": "blue",
    "Reliable": "green",
    "Sometimes late": "amber",
    "Consistently late": "red",
    "Not enough history": "gray",
    "Strong": "green",
    "Good": "green",
    "Watch": "amber",
    "Weak": "red",
}
_CELL_STYLES = {
    "green": "background-color:#dcf5e8;color:#0b6b42",
    "red": "background-color:#fde4e1;color:#a11c12",
    "amber": "background-color:#fdf0d3;color:#7d5200",
    "blue": "background-color:#e0eafb;color:#1b4488",
    "gray": "background-color:#e9ecf2;color:#465065",
}
MIME = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
}


def load_css() -> None:
    """Inject the stylesheet."""
    css = (Path(__file__).parents[1] / "assets" / "styles.css").read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


def page_header(title: str, subtitle: str) -> None:
    """Page title with a one-line explanation."""
    st.title(title, anchor=False)
    st.markdown(f'<p class="page-sub">{escape(subtitle)}</p>', unsafe_allow_html=True)


def badge(status: str) -> str:
    """HTML status badge."""
    return f'<span class="badge {STATUS_COLORS.get(status, "gray")}">{escape(status)}</span>'


def kpi_cards(cards: Iterable[dict[str, Any]]) -> None:
    """Row of KPI cards: ``label``, ``value``, optional ``tone`` and ``note``/``delta``."""
    html = []
    for card in cards:
        note = escape(card.get("note", ""))
        delta = card.get("delta")
        if delta is not None:
            arrow = "&#9650;" if delta >= 0 else "&#9660;"
            good = (delta >= 0) != card.get("lower_is_better", False)
            note = f'<span class="{"up" if good else "down"}">{arrow} {abs(delta):.1f}%</span> vs preceding period'
        html.append(
            f'<div class="kpi {card.get("tone", "")}"><div class="label">{escape(card["label"])}</div>'
            f'<div class="value" title="{escape(card.get("full", card["value"]))}">{escape(card["value"])}</div>'
            f'<div class="note">{note}</div></div>'
        )
    st.markdown(f'<div class="kpi-grid">{"".join(html)}</div>', unsafe_allow_html=True)


def empty_state(title: str, hint: str) -> None:
    """Shown instead of an empty table."""
    st.markdown(f'<div class="empty"><b>{escape(title)}</b>{escape(hint)}</div>', unsafe_allow_html=True)


def data_table(
    rows: list[dict],
    columns: dict[str, str],
    *,
    money: Iterable[str] = (),
    dates: Iterable[str] = (),
    status: str | None = None,
    wide: str | None = None,
    key: str | None = None,
    selectable: bool = False,
    multi: bool = False,
) -> list[int]:
    """Formatted table. Returns the indexes of selected rows."""
    frame = pd.DataFrame(
        [{label: row.get(field) for field, label in columns.items()} for row in rows], columns=list(columns.values())
    )
    config: dict[str, Any] = {}
    for field in money:
        frame[columns[field]] = frame[columns[field]].map(num)
    for field in dates:
        label = columns[field]
        frame[label] = pd.to_datetime(frame[label], errors="coerce")
        config[label] = st.column_config.DateColumn(format="DD MMM YYYY")
    if wide:
        config[columns[wide]] = st.column_config.TextColumn(width="large")
    # A Styler controls display only, so columns still sort by their numeric value.
    formats = {columns[field]: format_money for field in money}
    for label in frame.select_dtypes("float").columns.difference(list(formats)):
        formats[label] = "{:g}".format
    data = frame.style.format(formats, na_rep="-")
    # Rows that carry their own currency show it; base_* columns are already converted.
    for field in money:
        if not field.startswith("base_"):
            for currency in {row.get("currency") for row in rows} - {None}:
                matching = [index for index, row in enumerate(rows) if row.get("currency") == currency]
                data = data.format(partial(format_money, currency=currency), subset=(matching, [columns[field]]))
    if status:
        data = data.map(lambda v: _CELL_STYLES[STATUS_COLORS.get(v, "gray")], subset=[columns[status]])
    options: dict[str, Any] = {"hide_index": True, "column_config": config, "key": key}
    if len(rows) > 10:
        options["height"] = min(38 + 35 * len(rows), 560)
    if not selectable:
        st.dataframe(data, **options)
        return []
    # Streamlit remembers selected rows by position. A key made from the records themselves drops the
    # selection when the list changes, so an action can never reach a record that nobody picked.
    options["key"] = f"{key}-{crc32(repr([row.get('id', row.get('invoice_id')) for row in rows]).encode())}"
    event = st.dataframe(data, on_select="rerun", selection_mode="multi-row" if multi else "single-row", **options)
    return list(event.selection.rows)


def pager(data: dict, key: str) -> None:
    """Page selector bound to ``st.session_state[key]``."""
    left, right = st.columns([4, 1], vertical_alignment="center")
    left.caption(f"{data['total']:,} records - page {data['page']} of {data['pages']}")
    if data["pages"] > 1:
        right.number_input("Page", 1, data["pages"], key=key, label_visibility="collapsed")


def current_page(key: str, *filters: Any) -> int:
    """Current page, returning to the first one whenever a filter changes."""
    if st.session_state.get(f"{key}_filters") != filters:
        st.session_state[f"{key}_filters"] = filters
        st.session_state[key] = 1
    return st.session_state.get(key, 1)


def export_buttons(path: str, stem: str, formats: tuple[str, ...] = ("xlsx", "csv"), **params: Any) -> None:
    """Download buttons whose files are generated on click."""
    names = {"xlsx": "Excel", "csv": "CSV", "pdf": "PDF"}
    for column, fmt in zip(st.columns(len(formats)), formats, strict=True):
        column.download_button(
            names[fmt],
            data=api.file_loader(path, format=fmt, **params),
            file_name=f"{stem}.{fmt}",
            mime=MIME[fmt],
            icon=":material/download:",
            key=f"export-{path}-{fmt}-{stem}",
            on_click="ignore",
            width="stretch",
        )


@contextmanager
def api_errors():
    """Show API failures as messages instead of tracebacks."""
    try:
        yield
    except api.ApiError as exc:
        st.error(exc.message, icon=":material/error:")


def dialog(title: str, **options: Any):
    """``st.dialog`` that shows API failures as messages and forgets its input when it is closed.

    Number fields inside have no limits on purpose: Streamlit would keep the previous value of a
    field without telling the page. The server checks every limit and explains what is wrong.
    """

    def decorate(function: Callable[..., None]):
        @st.dialog(title, on_dismiss="rerun", **options)
        @wraps(function)
        def guarded(*args: Any, **kwargs: Any) -> None:
            with api_errors():
                function(*args, **kwargs)

        return guarded

    return decorate


def run_action(action: Callable[[], Any], success: str) -> None:
    """Perform a change, then rerun with a success toast; show an error otherwise.

    An action may return its own message when the outcome is only known afterwards.
    """
    with api_errors():
        with st.spinner("Saving ..."):
            message = action()
        flash(message if isinstance(message, str) else success)
        st.rerun()


@dialog("Please confirm")
def confirm(message: str, action: Callable[[], Any], success: str, button: str = "Confirm") -> None:
    """Confirmation dialog for consequential actions."""
    st.write(message)
    yes, no = st.columns(2)
    if yes.button(button, type="primary", width="stretch"):
        run_action(action, success)
    if no.button("Go back", width="stretch"):
        st.rerun()


def currency_inputs(key: str, existing: dict | None = None) -> dict:
    """Currency picker, plus the exchange rate when the currency is foreign."""
    base = base_currency()
    current = existing["currency"] if existing else base
    codes = list(dict.fromkeys([base, *CURRENCIES, current]))
    a, b = st.columns(2)
    code = a.selectbox("Currency", codes, codes.index(current), key=f"{key}_currency")
    if code == base:
        return {"currency": code, "exchange_rate": None}
    saved = num(existing["exchange_rate"]) if existing and code == current else None
    rate = b.number_input(f"{base} per 1 {code}", value=saved, format="%.6f", key=f"{key}_rate_{code}")
    return {"currency": code, "exchange_rate": None if rate is None else f"{rate:.6f}"}
