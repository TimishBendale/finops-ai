"""Decimal helpers implementing one rounding policy: ROUND_HALF_UP to 2 places."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
MAX_MONEY = Decimal("9999999999999.99")


def money(value: Decimal | int | float | str | None) -> Decimal:
    """Convert to a 2-decimal ``Decimal``; ``None`` (e.g. an empty SUM) becomes 0.00."""
    if value is None:
        return ZERO
    if isinstance(value, float):
        value = repr(value)
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def to_base(amount: Decimal | int, rate: Decimal | int | None) -> Decimal:
    """``amount`` of a foreign currency in the base currency at ``rate``."""
    value = money(Decimal(amount) * Decimal(1 if rate is None else rate))
    if abs(value) > MAX_MONEY:
        raise ValueError("The converted amount is too large.")
    return value


def percent(part: Decimal, whole: Decimal) -> Decimal:
    """``part`` as a percentage of ``whole`` with one decimal; 0 when ``whole`` is 0."""
    if not whole:
        return Decimal("0.0")
    return (part / whole * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


class InvoiceTotals(NamedTuple):
    """Computed invoice amounts."""

    line_totals: list[Decimal]
    subtotal: Decimal
    discount: Decimal
    tax_amount: Decimal
    total: Decimal


def calculate_invoice_totals(
    items: list[tuple[Decimal, Decimal]], discount: Decimal, tax_rate: Decimal
) -> InvoiceTotals:
    """Compute totals from ``(quantity, unit_price)`` pairs.

    Each line is rounded first, then summed. The discount is an absolute amount
    taken off the subtotal, and tax applies to the discounted amount.
    """
    if not items:
        raise ValueError("An invoice needs at least one item.")
    if any(quantity <= 0 for quantity, _ in items):
        raise ValueError("Quantities must be greater than zero.")
    if any(price < 0 for _, price in items):
        raise ValueError("Unit prices cannot be negative.")
    if not 0 <= tax_rate <= 100:
        raise ValueError("Tax percentage must be between 0 and 100.")
    line_totals = [money(quantity * price) for quantity, price in items]
    subtotal = sum(line_totals, ZERO)
    discount = money(discount)
    if discount < 0:
        raise ValueError("Discount cannot be negative.")
    if discount > subtotal:
        raise ValueError("Discount cannot exceed the subtotal.")
    tax_amount = money((subtotal - discount) * tax_rate / 100)
    total = subtotal - discount + tax_amount
    if total > MAX_MONEY:
        raise ValueError("Invoice total is too large.")
    return InvoiceTotals(line_totals, subtotal, discount, tax_amount, total)
