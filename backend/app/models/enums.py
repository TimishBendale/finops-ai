"""Domain vocabularies. Stored as strings and enforced by CHECK constraints."""

from __future__ import annotations

from enum import StrEnum


class CustomerStatus(StrEnum):
    ACTIVE = "Active"
    INACTIVE = "Inactive"


class InvoiceStatus(StrEnum):
    """``OVERDUE`` is derived from the due date and is never stored."""

    DRAFT = "Draft"
    PENDING = "Pending"
    PARTIALLY_PAID = "Partially Paid"
    PAID = "Paid"
    OVERDUE = "Overdue"
    CANCELLED = "Cancelled"


class PaymentMethod(StrEnum):
    BANK_TRANSFER = "Bank Transfer"
    CREDIT_CARD = "Credit Card"
    DEBIT_CARD = "Debit Card"
    CASH = "Cash"
    CHECK = "Check"
    OTHER = "Other"


class PaymentStatus(StrEnum):
    COMPLETED = "Completed"
    VOIDED = "Voided"


class ExpenseCategory(StrEnum):
    SALARIES = "Salaries"
    RENT = "Rent"
    UTILITIES = "Utilities"
    SOFTWARE = "Software subscriptions"
    MARKETING = "Marketing"
    TRANSPORTATION = "Transportation"
    OFFICE_SUPPLIES = "Office supplies"
    MAINTENANCE = "Maintenance"
    PROFESSIONAL_SERVICES = "Professional services"
    OTHER = "Other"


class ExpenseStatus(StrEnum):
    """Approved expenses are locked for everyone except admins."""

    PENDING = "Pending"
    APPROVED = "Approved"


class BankTransactionType(StrEnum):
    CREDIT = "Credit"
    DEBIT = "Debit"


class ReconciliationStatus(StrEnum):
    UNMATCHED = "Unmatched"
    SUGGESTED = "Suggested"
    MATCHED = "Matched"
    REJECTED = "Rejected"
    DUPLICATE = "Duplicate"
    NEEDS_REVIEW = "Needs Review"


class ApprovalStatus(StrEnum):
    PENDING = "Pending"
    APPROVED = "Approved"
    REJECTED = "Rejected"


class ApprovalAction(StrEnum):
    APPROVE_RECONCILIATION = "approve_reconciliation"


def sql_in(column: str, enum: type[StrEnum], exclude: tuple[StrEnum, ...] = ()) -> str:
    """Render a CHECK expression limiting ``column`` to the enum's values."""
    values = ", ".join(f"'{member.value}'" for member in enum if member not in exclude)
    return f"{column} IN ({values})"
