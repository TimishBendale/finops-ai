"""Text hygiene for untrusted input."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]+")
_SUFFIXES = {"inc", "llc", "ltd", "limited", "corp", "co", "company", "group", "plc", "pvt", "gmbh"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def clean_text(value: object, limit: int = 500) -> str:
    """Strip control/bidi characters, collapse whitespace and truncate."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", text)).strip()[:limit]


def spreadsheet_safe(value: object) -> object:
    """Neutralise strings a spreadsheet would execute as a formula."""
    if isinstance(value, str) and value.lstrip(" ").startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def normalize_name(name: str) -> str:
    """Lower-case a company name and drop punctuation and legal suffixes."""
    words = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()
    return " ".join(w for w in words if w not in _SUFFIXES)


def name_similarity(left: str, right: str) -> float:
    """Similarity of two company names between 0 and 1."""
    a, b = normalize_name(left), normalize_name(right)
    if not a or not b:
        return 0.0
    if a == b or f" {b} " in f" {a} " or f" {a} " in f" {b} ":
        return 1.0
    return SequenceMatcher(None, a, b).ratio()
