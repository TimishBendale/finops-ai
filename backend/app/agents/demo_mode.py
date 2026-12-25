"""Deterministic intent classification for Demo Mode. No LLM is involved."""

from __future__ import annotations

import re
from difflib import get_close_matches
from typing import Any

from backend.app.models.enums import ExpenseCategory
from backend.app.utils.dates import month_end, today
from backend.app.utils.text import normalize_name

# intent -> (agent, pattern). Order defines the order of the answer.
INTENTS: dict[str, tuple[str, str]] = {
    "invoice_lookup": ("reporting_agent", r"\binv-\d{4}-\d{4,}\b"),
    "outstanding_total": (
        "reporting_agent",
        r"\b(total|how much|what is|whats|my)\b.*\b(outstanding|receivables?|owed to (me|us))\b|\boutstanding balance\b",
    ),
    "collections": (
        "reporting_agent",
        r"\b(collect(ed)?|received|recent payments?|payments? (received|this|last|in)|money.*(come|came) in)\b",
    ),
    "open_invoices": (
        "reporting_agent",
        r"\b(unpaid|open|outstanding)\s+invoices?\b|\binvoices?\b.{0,20}\b(above|over|unpaid)\b(?!\s*\d+\s*days?)",
    ),
    "invoices_by_status": (
        "reporting_agent",
        r"(?<!partially )(?<!partial )\b(paid|draft|cancell?ed|pending)\s+invoices?\b|"
        r"\binvoices?\b.{0,25}\b(are|is|were|been)\s+(fully |already )?(paid|drafts?|cancell?ed|pending)\b(?! late)",
    ),
    "due_soon": (
        "reporting_agent",
        r"(?<!past )\bdue\b.{0,20}\b(next|this|coming|soon|today|tomorrow|in \d+|within)\b|"
        r"\bupcoming\b.{0,20}\b(invoices?|due|payments?)\b",
    ),
    "partially_paid": ("reporting_agent", r"\bpartial(ly)?[ -]?(paid|payments?)\b"),
    "comparison": ("reporting_agent", r"\b(compare|comparison|versus|vs\.?)\b"),
    "top_customers": (
        "reporting_agent",
        r"\b(top|best|biggest|largest)\b.{0,20}\b(customers?|clients?)\b(?!.*\b(owe|debt|overdue|outstanding)\b)",
    ),
    "expenses": (
        "reporting_agent",
        r"\b(expenses?|spend(ing)?|spent|costs?)\b(?!.*\b(increas\w*|rose|risen|grew|grown|higher|unusual\w*)\b)",
    ),
    "summary": (
        "reporting_agent",
        r"\b(financial (summary|report|overview|performance)|complete summary|kpis?|overview|"
        r"how (are|is) (we|my business|the business) doing)\b",
    ),
    "health_score": ("reporting_agent", r"\b(financial(ly)? health(y)?|health score|how healthy)\b"),
    "overdue_invoices": (
        "overdue_agent",
        r"\b(overdue|past due|late)\b.{0,15}\binvoices?\b|\binvoices?\b.{0,25}\b(overdue|past due|late)\b|"
        r"\b(overdue amount|how much is overdue|what is overdue)\b",
    ),
    "top_debtors": (
        "overdue_agent",
        r"\b(owes?|owing|debtors?)\b.{0,30}\b(most|money|us|me)\b|\b(most|highest|largest)\b.{0,20}\b(debt|outstanding|owed)\b"
        r"|\bcustomers?\b.{0,20}\bowe\b|\b(customers?|clients?)\b.{0,20}\b(outstanding|overdue|balances?)\b",
    ),
    "collection_priority": (
        "overdue_agent",
        r"\bpriorit\w+|\b(collect\w*|chase|contact|call|follow up)\b.{0,25}\bfirst\b",
    ),
    "payment_behaviour": (
        "overdue_agent",
        r"\b(pay|pays|paid|paying|payers?)\b.{0,25}\b(late|on time|slowly)\b|\b(late|slow) payers?\b|"
        r"\bpayment (behaviou?r|habits?|patterns?)\b|\b(consistently|usually|always|often)\b.{0,15}\blate\b",
    ),
    "aging": ("overdue_agent", r"\bag(e)?ing\b"),
    "reminders": ("overdue_agent", r"\b(reminders?|dunning|collection (letters?|emails?))\b"),
    "cash_flow": ("cash_flow_agent", r"\bcash[ -]?flow\b(?!.*\b(forecast|predict|next|future|project))"),
    "expense_changes": (
        "cash_flow_agent",
        r"\b(expenses?|spending|costs?)\b.*\b(increas\w*|rose|risen|grew|grown|higher|unusual\w*)\b|"
        r"\bunusual spending\b",
    ),
    "forecast": (
        "cash_flow_agent",
        r"\b(forecast\w*|predict\w*|project(ed|ion)s?|future (cash|balance)|expected cash|run out of (cash|money)|cash shortage)\b",
    ),
    "scenario": (
        "cash_flow_agent",
        r"\bwhat (if|happens (if|when)|would happen)\b|\bsimulat\w+|\bscenario\b|\bsuppose\b",
    ),
    "duplicates": ("anomaly_agent", r"\b(duplicates?|duplicated|paid twice|double payments?)\b"),
    "anomalies": (
        "anomaly_agent",
        r"\b(anomal\w+|suspicious|unusual (payments?|transactions?|activity)|irregular\w*|fraud\w*)\b",
    ),
    "reconciliation": (
        "reconciliation_agent",
        r"\b(reconcil\w+|match (my |the )?(bank|transactions?)|bank transactions?)\b",
    ),
}

WRITE_REQUEST = re.compile(
    r"^(please |can you |could you |i want you to )?(delete|remove|cancel|void|edit|change|update|modify|approve|"
    r"create|add|record|mark|send|transfer|pay)\b",
    re.IGNORECASE,
)
# "Create a reminder" asks for a draft or an analysis, not for a change to the books.
DRAFT_REQUEST = re.compile(
    r"^\W*(?:\w+ ){0,5}?(create|add|send|prepare)\b.{0,30}\b(reminders?|report|summary|forecast|scenario|simulation)\b",
    re.IGNORECASE,
)
GREETING = re.compile(r"^(hi|hello|hey|help|what can you do|who are you|thanks|thank you)\b[ ?!.]*$", re.IGNORECASE)
FOLLOW_UP = re.compile(r"^(and|what about|how about|same|now)\b", re.IGNORECASE)

_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_COUNT = r"(\d{1,2}|" + "|".join(_NUMBER_WORDS) + ")"
_PERIODS = [
    (r"\btoday\b", "today"),
    (r"\b(last|past) (7 days|week)\b|\bthis week\b", "last_7_days"),
    (r"\b(last|past) 30 days\b", "last_30_days"),
    (r"\b(last|previous) quarter\b", "previous_quarter"),
    (r"\b(this|current) quarter\b", "current_quarter"),
    (r"\b(last|past) (90 days|three months|3 months)\b", "last_90_days"),
    (r"\b(last|past) (12 months|twelve months|year)\b", "last_12_months"),
    (r"\b(last|previous) month\b", "previous_month"),
    (r"\b(this|current) month\b", "current_month"),
    (r"\b(this|current|financial|fiscal) year\b", "current_financial_year"),
]


# Words that carry meaning in the patterns above; close misspellings are mapped to them.
VOCABULARY = frozenset(
    """total outstanding balance balances receivable receivables overdue late invoice invoices customer customers
    client clients payment payments paid unpaid partially partial expense expenses spending costs collected received
    collect collecting prioritize prioritise priority reminder reminders duplicate duplicates suspicious unusual
    forecast predict cash flow compare comparison month months quarter year week previous current financial summary
    report health reconcile reconciliation transactions bank aging highest largest increase increased decrease revenue
    sales what which with owes owed most money consistently usually draft pending cancelled canceled upcoming""".split()  # noqa: SIM905
)
# Correct words that are easily mistaken for vocabulary.
_LEAVE_ALONE = frozenset(("have", "than", "that", "there", "their", "these", "when", "were"))


def correct_spelling(text: str, names: list[str]) -> str:
    """Repair small typing mistakes in finance words. Customer names stay as typed."""
    known = VOCABULARY | _LEAVE_ALONE | {part for name in names for part in normalize_name(name).split()}

    def fix(match: re.Match[str]) -> str:
        word = match[0]
        # "later" and "healthy" are other words, not misspellings of "late" and "health".
        if word in known or any(word.startswith(term) for term in VOCABULARY):
            return word
        close = get_close_matches(word, VOCABULARY, n=1, cutoff=0.83)
        return close[0] if close else word

    return re.sub(r"[a-z]{4,}", fix, text.lower())


def _number(text: str) -> int:
    return _NUMBER_WORDS.get(text) or int(text)


_FALLING = re.compile(
    r"\b(decreas\w*|fall\w*|drop\w*|reduc\w*|cut\w*|lower\w*|declin\w*|less|down|shrink\w*|minus)\b|-\s?[$\d]"
)
_MONEY = r"[$€£₹]?\s?(\d[\d,]*(?:\.\d+)?)\s*(k\b)?"


def _money(match: re.Match[str], group: int) -> float:
    return float(match[group].replace(",", "")) * (1000 if match[group + 1] else 1)


def scenario_changes(text: str) -> dict[str, Any]:
    """Assumptions named in a what-if question. Clauses inherit the subject before them."""
    changes: dict[str, Any] = {}
    subject = None
    for clause in re.split(r"\band\b|;|,(?!\d)", text):
        if re.search(r"\b(expenses?|spending|costs?)\b", clause):
            subject = "expense"
        elif re.search(r"\b(revenues?|sales|income|turnover)\b", clause):
            subject = "revenue"
        elif re.search(r"\boverdue\b", clause) and re.search(r"\b(collect\w*|pay|paid|recover\w*)\b", clause):
            changes["collect_overdue"] = True
            continue
        sign = -1 if _FALLING.search(clause) else 1
        if match := re.search(r"\b(\d{1,3})[ -]*days?\b", clause):
            if re.search(r"\b(late|later|delay\w*|slower)\b", clause):
                changes["payment_delay_days"] = min(int(match[1]), 180)
        elif match := re.search(r"(\d+(?:\.\d{1,2})?)\s*(?:%|percent)", clause):
            if subject:
                changes[f"{subject}_change_pct"] = sign * float(match[1])
        elif subject == "expense" and (match := re.search(_MONEY, clause)):
            changes["monthly_expense_change"] = round(sign * _money(match, 1), 2)
    return changes


def extract_parameters(message: str, customer_names: list[str], corrected: str | None = None) -> dict[str, Any]:
    """Pull periods, day counts, limits, invoice numbers and a customer from the text."""
    text = corrected or message.lower()
    params: dict[str, Any] = {}
    for pattern, period in _PERIODS:
        if re.search(pattern, text):
            params["period_args"] = {"period": period}
            break
    if match := re.search(r"\b(?:next|coming|for|in)\s+(?:the next\s+)?(\d{1,3})\s*days?\b", text):
        params["horizon_days"] = min(max(int(match[1]), 1), 90)
    elif re.search(r"\bnext (month)\b", text):
        params["horizon_days"] = 30
    elif re.search(r"\bnext week\b", text):
        params["horizon_days"] = 7
    elif re.search(r"\bnext (quarter|three months|3 months)\b", text):
        params["horizon_days"] = 90
    if match := re.search(r"\b(more than|over|at least|by)\s+(?:more than\s+)?(\d{1,4})\s*days?\b", text):
        strict = "at least" not in match[0]
        params["min_days"] = int(match[2]) + (1 if strict else 0)
    if match := re.search(
        rf"\b(?:top|the|first|largest|biggest)\s+{_COUNT}\b(?!\s*(?:days?|months?|weeks?))", text
    ) or re.search(rf"\b{_COUNT}\s+(?:largest |biggest |top )?(?:customers?|clients?|debtors?)\b", text):
        params["top_n"] = min(max(_number(match[1]), 1), 50)
    elif re.search(r"\b(which|what) (customer|client)\b.*\b(most)\b", text):
        params["top_n"] = 1
    if match := re.search(
        rf"\b(above|over|more than|greater than|exceeding|at least)\s+{_MONEY}(?!\s*(?:days?|months?|%|percent))(?![\d,.]*\d)",
        text,
    ):
        params["above"] = round(_money(match, 2) - (0.01 if match[1] == "at least" else 0), 2)
        params["overdue"] = "overdue" in text
    if match := re.search(r"\b(paid|draft|cancell?ed|pending)s?\b", text):
        params["status"] = "Cancelled" if match[1].startswith("cancel") else match[1].title()
    if match := re.search(r"\bwithin\s+(?:the next\s+)?(\d{1,3})\s*days?\b", text):
        params["due_within"] = int(match[1])
    elif re.search(r"\btoday\b", text):
        params["due_within"] = 0
    elif re.search(r"\btomorrow\b", text):
        params["due_within"] = 1
    elif re.search(r"\bthis month\b", text):
        params["due_within"] = (month_end(today()) - today()).days
    category = next((c.value for c in ExpenseCategory if re.search(rf"\b{re.escape(c.value.lower())}\b", text)), None)
    if category and category != "Other":
        params["category"] = category
    if numbers := re.findall(r"\binv-\d{4}-\d{4,}\b", text):
        params["invoice_numbers"] = list(dict.fromkeys(n.upper() for n in numbers))
    haystack = f" {normalize_name(message)} "
    named = [n for n in customer_names if normalize_name(n) and f" {normalize_name(n)} " in haystack]
    if named:
        params["customer"] = max(named, key=len)
    elif match := re.search(r"\bdoes (?!(?:my|our|the|a|any|each)\b)(.{2,60}?) owe\b", message, re.IGNORECASE):
        params["customer"] = match[1]  # the tool reports an unknown name
    return params


def agents_for(intents: list[str]) -> list[str]:
    """Specialists responsible for the given intents, without repetition."""
    special = {"customer_lookup": "reporting_agent"}
    names = [INTENTS[i][0] if i in INTENTS else special.get(i) for i in intents]
    return [n for n in dict.fromkeys(names) if n]


def classify(
    message: str, customer_names: list[str], history: list[dict[str, Any]]
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Return ``(intents, agents, parameters)``."""
    text = correct_spelling(message, customer_names)
    params = extract_parameters(message, customer_names, text)
    if GREETING.match(message.strip()):
        return ["help"], [], params
    if WRITE_REQUEST.match(message.strip()) and not DRAFT_REQUEST.match(text):
        return ["write_request"], [], params
    intents = [intent for intent, (_, pattern) in INTENTS.items() if re.search(pattern, text)]
    # "forecast my cash flow" is about the future, not history.
    if "forecast" in intents and "cash_flow" in intents:
        intents.remove("cash_flow")
    if "scenario" in intents:
        # The rest of the sentence names the assumptions, not further questions.
        params["scenario"] = scenario_changes(text)
        return ["scenario"], agents_for(["scenario"]), params
    if "collection_priority" in intents:
        intents = [i for i in intents if i not in ("collections", "overdue_invoices")]
    if "customer" in params and not set(intents) & {"reminders", "invoice_lookup", "payment_behaviour"}:
        intents = ["customer_lookup"]
    if not intents and (params or FOLLOW_UP.match(message.strip())):
        previous = next((m["intents"] for m in reversed(history) if m.get("intents")), [])
        intents = [i for i in previous if i in INTENTS and i != "invoice_lookup"]
    return intents or ["unsupported"], agents_for(intents), params
