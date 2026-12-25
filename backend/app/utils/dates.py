"""Date helpers and dashboard period presets."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import NamedTuple


def utcnow() -> datetime:
    """Current UTC time without tzinfo (portable across SQL Server and SQLite)."""
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def today() -> date:
    """Current local business date."""
    return date.today()


# Dates outside this range are typing mistakes, and extreme ones overflow date arithmetic.
EARLIEST, LATEST = date(2000, 1, 1), date(2100, 12, 31)


def plausible(value: date) -> date:
    """Return the date, or raise ``ValueError`` when the year must be a mistake."""
    if not EARLIEST <= value <= LATEST:
        raise ValueError(f"Use a date between {EARLIEST.year} and {LATEST.year}.")
    return value


class DateRange(NamedTuple):
    """Inclusive date range."""

    start: date
    end: date

    @property
    def days(self) -> int:
        """Number of days, inclusive."""
        return (self.end - self.start).days + 1

    def previous(self) -> DateRange:
        """The equally long range immediately before this one."""
        end = self.start - timedelta(days=1)
        return DateRange(end - timedelta(days=self.days - 1), end)


class Period(StrEnum):
    """Named reporting periods."""

    TODAY = "today"
    LAST_7_DAYS = "last_7_days"
    LAST_30_DAYS = "last_30_days"
    LAST_90_DAYS = "last_90_days"
    CURRENT_MONTH = "current_month"
    PREVIOUS_MONTH = "previous_month"
    CURRENT_QUARTER = "current_quarter"
    PREVIOUS_QUARTER = "previous_quarter"
    CURRENT_FINANCIAL_YEAR = "current_financial_year"
    LAST_12_MONTHS = "last_12_months"
    CUSTOM = "custom"


def add_months(value: date, months: int) -> date:
    """First day of the month ``months`` away from ``value``'s month."""
    index = value.year * 12 + value.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def month_end(value: date) -> date:
    """Last day of ``value``'s month."""
    return add_months(value, 1) - timedelta(days=1)


def resolve_period(
    period: Period,
    start: date | None = None,
    end: date | None = None,
    fiscal_start_month: int = 1,
    now: date | None = None,
) -> DateRange:
    """Translate a named period into concrete dates."""
    now = now or today()
    first = now.replace(day=1)
    if period is Period.CUSTOM:
        if start is None or end is None:
            raise ValueError("A custom period needs both start_date and end_date.")
        plausible(start), plausible(end)
        if end < start:
            raise ValueError("end_date cannot be before start_date.")
        if (end - start).days > 3660:
            raise ValueError("A custom period cannot exceed ten years.")
        return DateRange(start, end)
    if period is Period.PREVIOUS_MONTH:
        return DateRange(add_months(first, -1), first - timedelta(days=1))
    quarter = date(now.year, (now.month - 1) // 3 * 3 + 1, 1)
    if period is Period.CURRENT_QUARTER:
        return DateRange(quarter, now)
    if period is Period.PREVIOUS_QUARTER:
        return DateRange(add_months(quarter, -3), quarter - timedelta(days=1))
    if period is Period.CURRENT_FINANCIAL_YEAR:
        year = now.year if now.month >= fiscal_start_month else now.year - 1
        return DateRange(date(year, fiscal_start_month, 1), now)
    if period is Period.CURRENT_MONTH:
        return DateRange(first, now)
    if period is Period.LAST_12_MONTHS:
        return DateRange(add_months(first, -11), now)
    back = {Period.TODAY: 0, Period.LAST_7_DAYS: 6, Period.LAST_30_DAYS: 29, Period.LAST_90_DAYS: 89}
    return DateRange(now - timedelta(days=back[period]), now)


def month_keys(rng: DateRange) -> list[str]:
    """All ``YYYY-MM`` keys touched by ``rng``, so charts show empty months as zero."""
    keys, cursor = [], rng.start.replace(day=1)
    while cursor <= rng.end:
        keys.append(f"{cursor:%Y-%m}")
        cursor = add_months(cursor, 1)
    return keys
