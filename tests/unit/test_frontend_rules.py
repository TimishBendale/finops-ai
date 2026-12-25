"""Rules for the interface that are easy to break when a page is edited."""

import ast
from pathlib import Path

PAGES = sorted((Path(__file__).resolve().parents[2] / "frontend").rglob("*.py"))


def calls(name: str):
    for path in PAGES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name:
                yield f"{path.name}:{node.lineno}", node


def test_number_fields_have_no_silent_limits():
    """Streamlit keeps the previous value when a typed number breaks a limit, without telling the page."""
    limited = [
        where
        for where, node in calls("number_input")
        if ast.unparse(node.args[0]) != "'Page'"  # page turning changes no data
        and (len(node.args) > 1 or {k.arg for k in node.keywords} & {"min_value", "max_value"})
    ]
    assert limited == []


def test_dialogs_use_the_shared_wrapper():
    """The wrapper shows API failures as messages and forgets cancelled input."""
    assert [where for where, _ in calls("dialog") if not where.startswith("ui.py")] == []
