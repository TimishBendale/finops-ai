"""Plotly charts in one visual style.

The categorical palette keeps adjacent colours distinguishable with colour vision
deficiency, and colours follow the entity (cash in is always teal). Red is reserved
for overdue amounts.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from frontend.components.ui import data_table, empty_state
from frontend.utils.formatting import currency_symbol, num

NAVY, TEAL, ORANGE, VIOLET, MAGENTA, SKY = "#1f4e9e", "#0e9384", "#d9822b", "#7a5af8", "#c4457a", "#5b8def"
PALETTE = (NAVY, TEAL, ORANGE, VIOLET, MAGENTA, SKY)
INK, MUTED, GRID = "#14213d", "#5a6478", "#e6eaf2"
STATUS = {
    "Paid": "#15875a",
    "Pending": SKY,
    "Partially Paid": "#d9a21b",
    "Overdue": "#c8372d",
    "Draft": "#9aa4b8",
    "Cancelled": "#5f6b82",
}
# One hue getting darker with age: the buckets are ordered.
AGING = ("#8fb3e8", "#6794db", "#3f73c4", "#1f4e9e", "#14356e")
CONFIG = {"displayModeBar": False}


def _layout(
    figure: go.Figure, title: str, height: int = 320, legend: bool = False, money_axis: str | None = "y"
) -> go.Figure:
    figure.update_layout(
        title={"text": title, "font": {"size": 15, "color": INK}, "x": 0.02, "xref": "container"},
        height=height,
        margin={"l": 8, "r": 16, "t": 64 if legend else 46, "b": 8},
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        font={"color": MUTED, "size": 12},
        hoverlabel={"bgcolor": "#ffffff", "font": {"color": INK}},
        showlegend=legend,
        legend={"orientation": "h", "y": 1.0, "yanchor": "bottom", "x": 0},
        bargap=0.35,
        bargroupgap=0.08,
        barcornerradius=4,
    )
    figure.update_xaxes(gridcolor=GRID, zeroline=False, showgrid=money_axis == "x", automargin=True)
    figure.update_yaxes(gridcolor=GRID, zerolinecolor="#b8c1d3", showgrid=money_axis == "y", automargin=True)
    if money_axis:
        getattr(figure, f"update_{money_axis}axes")(tickprefix=currency_symbol(), tickformat="~s")
    return figure


def show(figure: go.Figure | None, key: str) -> None:
    """Render a chart inside a card, or an empty state."""
    with st.container(border=True, key=f"card-{key}"):
        if figure is None:
            empty_state("Nothing to show", "There is no data for this selection.")
        else:
            st.plotly_chart(figure, key=key, config=CONFIG, theme=None)


def _hover(label: str = "%{x}") -> str:
    return f"{label}<br><b>{currency_symbol()}%{{value:,.2f}}</b><extra>%{{fullData.name}}</extra>"


def _month(value: str) -> str:
    return f"{pd.Timestamp(value + '-01'):%b %Y}"


def _month_axis(figure: go.Figure, rows: list[dict]) -> go.Figure:
    """Short horizontal labels; the year appears once per calendar year."""
    months = [pd.Timestamp(r["month"] + "-01") for r in rows]
    short = [f"{m:%b}<br>{m:%Y}" if n == 0 or m.month == 1 else f"{m:%b}" for n, m in enumerate(months)]
    figure.update_xaxes(tickmode="array", tickvals=[f"{m:%b %Y}" for m in months], ticktext=short, tickangle=0)
    return figure


def line(rows: list[dict], x: str, y: str, title: str, color: str = NAVY) -> go.Figure | None:
    """Single-series monthly trend."""
    if not rows:
        return None
    figure = go.Figure(
        go.Scatter(
            x=[_month(r[x]) for r in rows],
            y=[num(r[y]) for r in rows],
            name=title,
            mode="lines+markers",
            line={"color": color, "width": 2},
            marker={"size": 8, "line": {"color": "#fff", "width": 2}},
            hovertemplate=f"%{{x}}<br><b>{currency_symbol()}%{{y:,.2f}}</b><extra></extra>",
        )
    )
    _layout(figure, title).update_layout(hovermode="x")
    figure.update_yaxes(rangemode="tozero")
    return _month_axis(figure, rows)


def grouped_bars(
    rows: list[dict], x: str, series: dict[str, str], title: str, colors: tuple[str, ...] = (TEAL, ORANGE)
) -> go.Figure | None:
    """Two or more measures side by side."""
    if not rows:
        return None
    labels = [_month(r[x]) if x == "month" else str(r[x]) for r in rows]
    figure = go.Figure(
        [
            go.Bar(
                x=labels,
                y=[num(r[field]) for r in rows],
                name=name,
                marker_color=color,
                hovertemplate=_hover().replace("%{value", "%{y"),
            )
            for (field, name), color in zip(series.items(), colors, strict=False)
        ]
    )
    _layout(figure, title, legend=len(series) > 1)
    return _month_axis(figure, rows) if x == "month" else figure


def net_bars(rows: list[dict], title: str) -> go.Figure | None:
    """Net cash flow; months below zero are red and drop below the axis."""
    if not rows:
        return None
    values = [num(r["net"]) for r in rows]
    figure = go.Figure(
        go.Bar(
            x=[_month(r["month"]) for r in rows],
            y=values,
            name="Net cash flow",
            marker_color=["#15875a" if v >= 0 else "#c8372d" for v in values],
            hovertemplate=f"%{{x}}<br><b>{currency_symbol()}%{{y:,.2f}}</b><extra></extra>",
        )
    )
    return _month_axis(_layout(figure, title), rows)


def _distinct(names: list[str]) -> list[str]:
    """Number repeated names; Plotly would stack two customers called the same in one bar."""
    seen: dict[str, int] = {}
    result = []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        result.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return result


def horizontal_bars(rows: list[dict], label: str, value: str, title: str, color: str = NAVY) -> go.Figure | None:
    """Ranking with direct value labels."""
    rows = [r for r in rows if num(r[value])]
    if not rows:
        return None
    ordered = rows[::-1]  # Plotly draws from the bottom up
    values = [num(r[value]) for r in ordered]
    names = _distinct([str(r[label]) for r in ordered])
    figure = go.Figure(
        go.Bar(
            x=values,
            y=names,
            orientation="h",
            name=title,
            marker_color=color,
            text=[f"{currency_symbol()}{v:,.0f}" for v in values],
            textposition="outside",
            cliponaxis=False,
            textfont={"color": INK},
            hovertemplate=f"%{{y}}<br><b>{currency_symbol()}%{{x:,.2f}}</b><extra></extra>",
        )
    )
    _layout(figure, title, height=max(200, 90 + 34 * len(rows)), money_axis="x")
    figure.update_xaxes(range=[0, max(values) * 1.22], showticklabels=False, showgrid=False)
    return figure


def status_donut(rows: list[dict], title: str) -> go.Figure | None:
    """Invoice count per status with labels on the slices."""
    if not rows:
        return None
    order = [s for s in STATUS if any(r["status"] == s for r in rows)]
    by_status = {r["status"]: r for r in rows}
    counts = [by_status[s]["count"] for s in order]
    figure = go.Figure(
        go.Pie(
            labels=order,
            values=counts,
            hole=0.62,
            sort=False,
            direction="clockwise",
            marker={"colors": [STATUS[s] for s in order], "line": {"color": "#fff", "width": 2}},
            textinfo="none",
            customdata=[num(by_status[s]["amount"]) for s in order],
            hovertemplate=f"%{{label}}<br><b>%{{value}} invoices</b> (%{{percent}})<br>{currency_symbol()}%{{customdata[0]:,.2f}}<extra></extra>",
        )
    )
    _layout(figure, title, legend=True, money_axis=None)
    figure.update_layout(
        legend={"orientation": "v", "x": 1.02, "xanchor": "left", "y": 0.5, "yanchor": "middle"},
        margin={"t": 46},
        annotations=[
            {"text": f"<b>{sum(counts)}</b><br>invoices", "showarrow": False, "font": {"size": 15, "color": INK}}
        ],
    )
    # Counts in the legend, so slices are readable without relying on colour or hover.
    figure.data[0].labels = [f"{s} ({c})" for s, c in zip(order, counts, strict=True)]
    return figure


def aging_bars(rows: list[dict], title: str) -> go.Figure | None:
    """Receivables by age bucket."""
    if not any(num(r["amount"]) for r in rows):
        return None
    values = [num(r["amount"]) for r in rows]
    figure = go.Figure(
        go.Bar(
            x=[r["bucket"] for r in rows],
            y=values,
            marker_color=list(AGING),
            name="Balance",
            text=[f"{currency_symbol()}{v:,.0f}" for v in values],
            textposition="outside",
            cliponaxis=False,
            textfont={"color": INK},
            hovertemplate=f"%{{x}}<br><b>{currency_symbol()}%{{y:,.2f}}</b><extra></extra>",
        )
    )
    return _layout(figure, title)


def forecast(rows: list[dict], title: str, threshold: float | None = None) -> go.Figure | None:
    """Expected balance with the low-high range as a band."""
    if not rows:
        return None
    days = [r["date"] for r in rows]
    hover = f"<b>{currency_symbol()}%{{y:,.2f}}</b>"
    figure = go.Figure(
        [
            go.Scatter(
                x=days,
                y=[num(r["high"]) for r in rows],
                name="High case",
                mode="lines",
                showlegend=False,
                line={"width": 0},
                hovertemplate=hover,
            ),
            go.Scatter(
                x=days,
                y=[num(r["low"]) for r in rows],
                name="Low case",
                mode="lines",
                showlegend=False,
                line={"width": 0},
                fill="tonexty",
                fillcolor="rgba(91,141,239,.18)",
                hovertemplate=hover,
            ),
            go.Scatter(
                x=[None],
                y=[None],
                name="Low to high case",
                mode="markers",
                marker={"color": "rgba(91,141,239,.35)", "size": 12, "symbol": "square"},
            ),
            go.Scatter(
                x=days,
                y=[num(r["balance"]) for r in rows],
                name="Expected balance",
                mode="lines",
                line={"color": NAVY, "width": 2},
                hovertemplate=hover,
            ),
        ]
    )
    if threshold:
        figure.add_hline(
            y=threshold,
            line={"color": "#c8372d", "width": 1, "dash": "dash"},
            annotation={"text": "Low cash threshold", "font": {"color": "#a11c12"}},
        )
    _layout(figure, title, height=380, legend=True).update_layout(hovermode="x unified")
    figure.update_xaxes(tickformat="%d %b", hoverformat="%d %b %Y")
    return figure


def two_lines(rows: list[dict], x: str, series: dict[str, str], title: str) -> go.Figure | None:
    """Daily balances of the current forecast (dashed) and a scenario."""
    if not rows:
        return None
    styles = ({"color": MUTED, "width": 2, "dash": "dash"}, {"color": ORANGE, "width": 2})
    figure = go.Figure(
        [
            go.Scatter(
                x=[r[x] for r in rows],
                y=[num(r[key]) for r in rows],
                name=name,
                mode="lines",
                line=style,
                hovertemplate=f"<b>{currency_symbol()}%{{y:,.2f}}</b>",
            )
            for (key, name), style in zip(series.items(), styles, strict=True)
        ]
    )
    _layout(figure, title, height=360, legend=True).update_layout(hovermode="x unified")
    figure.update_xaxes(tickformat="%d %b", hoverformat="%d %b %Y")
    return figure


def render_spec(spec: dict[str, Any], key: str) -> None:
    """Draw a chart described by an AI agent."""
    kind, rows, x, series = spec["kind"], spec["rows"], spec["x"], spec["series"]
    first = next(iter(series))
    if kind == "bar_h":
        figure = horizontal_bars(rows, x, first, spec["title"])
    elif kind == "bar_grouped":
        figure = grouped_bars(rows, x, series, spec["title"])
    elif kind == "forecast":
        figure = forecast(rows, spec["title"])
    elif kind == "lines":
        figure = two_lines(rows, x, series, spec["title"])
    else:
        figure = aging_bars(rows, spec["title"])
    show(figure, key)


def render_table(spec: dict[str, Any], key: str) -> None:
    """Show a table described by an AI agent."""
    st.markdown(f"**{spec['title']}**".replace("$", "\\$"))
    columns = spec["columns"]
    dates = [c for c in columns if c == "date" or c.endswith("_date")]
    status = next((c for c in ("status", "severity", "priority", "pattern") if c in columns), None)
    data_table(spec["rows"], columns, money=spec["money"], dates=dates, status=status, key=key)
