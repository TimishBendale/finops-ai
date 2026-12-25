"""Deterministic intent classification."""

import pytest

from backend.app.agents.demo_mode import classify

NAMES = ["Acme Logistics LLC", "Zenith Foods"]


@pytest.mark.parametrize(
    ("question", "intents"),
    [
        ("What is my total outstanding balance?", ["outstanding_total"]),
        ("How much money did I collect this month?", ["collections"]),
        ("Which invoices are overdue?", ["overdue_invoices"]),
        ("Show invoices overdue by more than 30 days.", ["overdue_invoices"]),
        ("Which customer owes the most money?", ["top_debtors"]),
        ("Show my top five customers.", ["top_customers"]),
        ("What were my total expenses last month?", ["expenses"]),
        ("Compare this month with last month.", ["comparison"]),
        ("Predict my cash flow for the next 30 days.", ["forecast"]),
        ("Identify duplicate payments.", ["duplicates"]),
        ("Reconcile my recent bank transactions.", ["reconciliation"]),
        ("Generate payment reminders for overdue customers.", ["reminders"]),
        ("Give me a complete financial summary.", ["summary"]),
        ("Which expenses increased significantly?", ["expense_changes"]),
        ("Show customers with partially paid invoices.", ["partially_paid"]),
        ("Show the invoice aging report", ["aging"]),
        ("Any suspicious transactions?", ["anomalies"]),
        ("What was my net cash flow this year?", ["cash_flow"]),
        ("Status of INV-2026-0007", ["invoice_lookup"]),
        ("How much does Acme Logistics owe?", ["customer_lookup"]),
        (
            "Show overdue invoices, identify the three customers who owe the most, and draft payment reminders.",
            ["overdue_invoices", "top_debtors", "reminders"],
        ),
        ("hello", ["help"]),
        ("Delete invoice INV-2026-0001", ["write_request"]),
        ("Who won the football game?", ["unsupported"]),
    ],
)
def test_supported_questions(question, intents):
    assert classify(question, NAMES, [])[0] == intents


@pytest.mark.parametrize(
    ("question", "key", "value"),
    [
        ("overdue by more than 30 days", "min_days", 31),
        ("overdue at least 30 days", "min_days", 30),
        ("forecast for the next 60 days", "horizon_days", 60),
        ("forecast the next 500 days", "horizon_days", 90),
        ("the three customers who owe the most", "top_n", 3),
        ("which customer owes the most", "top_n", 1),
        ("top 10 customers", "top_n", 10),
        ("expenses last month", "period_args", {"period": "previous_month"}),
        ("reminder for zenith foods", "customer", "Zenith Foods"),
    ],
)
def test_parameters(question, key, value):
    assert classify(question, NAMES, [])[2][key] == value


def test_follow_up_reuses_the_previous_intent():
    history = [{"intents": ["expenses"]}]
    intents, agents, params = classify("and this month?", NAMES, history)
    assert (intents, agents) == (["expenses"], ["reporting_agent"])
    assert params["period_args"] == {"period": "current_month"}
    assert classify("and this month?", NAMES, [])[0] == ["unsupported"]
