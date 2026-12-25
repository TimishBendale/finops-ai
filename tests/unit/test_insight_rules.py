"""Pure rules behind priorities, the health score and what-if scenarios."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from backend.app.agents.demo_mode import correct_spelling, extract_parameters, scenario_changes
from backend.app.agents.evidence import SOURCES, collect
from backend.app.agents.tools import TOOL_ARGS
from backend.app.services.collections_service import Behaviour, priority_level, priority_score
from backend.app.services.forecast_service import ForecastInputs, Receivable, compute_forecast
from backend.app.services.health_service import grade, scaled
from backend.app.utils.dates import Period, resolve_period

NOW = date(2026, 7, 1)


@pytest.mark.parametrize(
    ("balance", "days", "late", "expected"),
    [
        ("1000", 90, 1.0, 100),  # every factor at its maximum
        ("1000", 400, 1.0, 100),  # age is capped at 90 days
        ("500", 45, 0.0, 20 + 18 + 0),
        ("250", 9, None, 10 + 4 + 12),  # unknown history gets half of 25, rounded
    ],
)
def test_priority_score(balance, days, late, expected):
    score, reasons = priority_score(D(balance), D("1000"), days, late)
    assert score == expected
    assert len(reasons) == 3


def test_priority_levels_and_zero_denominator():
    assert [priority_level(s) for s in (60, 59, 35, 34)] == ["High", "Medium", "Medium", "Low"]
    assert priority_score(D(0), D(0), 1, None)[0] == 12


@pytest.mark.parametrize(
    ("delays", "pattern", "trend"),
    [
        ([], "Not enough history", "Not enough history"),
        ([20, 30], "Not enough history", "Not enough history"),
        ([5, 6, 7], "Consistently late", "Not enough history"),
        ([-3, 0, -1, -2, 0, -1], "Reliable", "Stable"),
        ([-3, 0, 12, 0], "Sometimes late", "Not enough history"),
        ([0, 0, 0, 20, 20, 20], "Sometimes late", "Getting slower"),
        ([20, 20, 20, 0, 0, 0], "Sometimes late", "Getting faster"),
    ],
)
def test_payment_behaviour(delays, pattern, trend):
    behaviour = Behaviour(1, "Acme", delays)
    assert (behaviour.pattern, behaviour.trend) == (pattern, trend)


@pytest.mark.parametrize(
    ("value", "worst", "best", "expected"),
    [
        ("95", 60, 95, 100),
        ("60", 60, 95, 0),
        ("10", 60, 95, 0),
        ("30", 60, 0, 50),
        ("-5", 30, 0, 100),
        ("0", 60, 0, 100),
    ],
)
def test_scaled(value, worst, best, expected):
    assert scaled(D(value), worst, best) == expected


def test_grades():
    assert [grade(s) for s in (80, 79, 60, 59, 40, 39)] == ["Strong", "Good", "Good", "Watch", "Watch", "Weak"]


def inputs(**changes) -> ForecastInputs:
    values = {
        "as_of": NOW,
        "opening_balance": D("1000"),
        "receivables": [Receivable("LATE", NOW - timedelta(days=10), D("500")), Receivable("NEW", NOW, D("200"))],
        "average_delay_days": 5,
        "collection_lag_days": 90,
        "monthly_new_sales": D(0),
        "collection_rate": D(1),
        "monthly_expenses": D(0),
        "low_cash_threshold": D(0),
    }
    return ForecastInputs(**values | changes)


def test_collecting_everything_overdue():
    """The late invoice counts in full (500), the current one stays at 95% of 200."""
    assert compute_forecast(inputs(overdue_collected=True), 30)["closing_balance"] == D("1690.00")
    assert compute_forecast(inputs(), 30)["closing_balance"] == D("1615.00")  # 85% of 500


def test_extra_delay_moves_receipts_out_of_the_horizon():
    assert compute_forecast(inputs(extra_delay_days=30), 30)["closing_balance"] == D("1000.00")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("what if expenses increase by 20%?", {"expense_change_pct": 20.0}),
        ("what if revenue falls by 15 percent", {"revenue_change_pct": -15.0}),
        ("what if customers pay 30 days late?", {"payment_delay_days": 30}),
        ("what happens if customers delay payments by 30 days", {"payment_delay_days": 30}),
        ("what if all overdue invoices are collected", {"collect_overdue": True}),
        ("what if i reduce monthly expenses by $5,000", {"monthly_expense_change": -5000.0}),
        ("what if expenses rise 10% and revenue drops 5%", {"expense_change_pct": 10.0, "revenue_change_pct": -5.0}),
        ("what if it rains", {}),
    ],
)
def test_scenario_wording(text, expected):
    assert scenario_changes(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [("above $2,000", 2000), ("over 2.5k", 2500), ("at least 100", 99.99), ("overdue by more than 30 days", None)],
)
def test_amount_threshold(text, expected):
    assert extract_parameters(f"customers owing {text}", []).get("above") == expected


def test_spelling_leaves_names_and_ordinary_words_alone():
    assert correct_spelling("totl outstandng balnce", []) == "total outstanding balance"
    assert correct_spelling("later payments from Invoyce Ltd", ["Invoyce Ltd"]) == "later payments from invoyce ltd"


@pytest.mark.parametrize(
    ("now", "previous", "current"),
    [
        (date(2026, 1, 1), (date(2025, 10, 1), date(2025, 12, 31)), date(2026, 1, 1)),
        (date(2024, 5, 31), (date(2024, 1, 1), date(2024, 3, 31)), date(2024, 4, 1)),
        (date(2026, 12, 31), (date(2026, 7, 1), date(2026, 9, 30)), date(2026, 10, 1)),
    ],
)
def test_quarters(now, previous, current):
    assert tuple(resolve_period(Period.PREVIOUS_QUARTER, now=now)) == previous
    assert tuple(resolve_period(Period.CURRENT_QUARTER, now=now)) == (current, now)


def test_every_tool_names_its_source():
    assert SOURCES.keys() == TOOL_ARGS.keys()


def test_evidence_lists_references_and_skips_failures():
    data = {
        "count": 12,
        "start": "2026-01-01",
        "end": "2026-01-31",
        "payments": [{"reference": f"P{i}"} for i in range(12)],
    }
    ok = {"name": "get_recent_payments", "data": data, "error": None}
    [entry] = collect([ok, {"name": "get_total_outstanding", "data": None, "error": "no"}])
    assert (entry["records"], entry["period"]) == (12, "2026-01-01 to 2026-01-31")
    assert (len(entry["references"]), entry["more_references"]) == (8, 4)
