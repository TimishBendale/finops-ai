"""Role-based access control: the single source of truth for who may do what."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """User roles."""

    ADMIN = "ADMIN"
    ACCOUNTANT = "ACCOUNTANT"
    VIEWER = "VIEWER"


class Permission(StrEnum):
    """Fine-grained permissions checked by services and AI tools."""

    DASHBOARD_READ = "dashboard:read"
    CUSTOMER_READ = "customer:read"
    CUSTOMER_WRITE = "customer:write"
    INVOICE_READ = "invoice:read"
    INVOICE_WRITE = "invoice:write"
    PAYMENT_READ = "payment:read"
    PAYMENT_WRITE = "payment:write"
    PAYMENT_VOID = "payment:void"
    EXPENSE_READ = "expense:read"
    EXPENSE_WRITE = "expense:write"
    EXPENSE_APPROVE = "expense:approve"
    RECONCILIATION_READ = "reconciliation:read"
    RECONCILIATION_WRITE = "reconciliation:write"
    RECONCILIATION_APPROVE = "reconciliation:approve"
    REPORT_READ = "report:read"
    AI_USE = "ai:use"
    AI_PROPOSE = "ai:propose"
    USER_MANAGE = "user:manage"
    AUDIT_READ = "audit:read"
    SETTINGS_MANAGE = "settings:manage"


_VIEWER = {
    Permission.DASHBOARD_READ,
    Permission.CUSTOMER_READ,
    Permission.INVOICE_READ,
    Permission.PAYMENT_READ,
    Permission.EXPENSE_READ,
    Permission.REPORT_READ,
    Permission.AI_USE,
}
_ACCOUNTANT = _VIEWER | {
    Permission.CUSTOMER_WRITE,
    Permission.INVOICE_WRITE,
    Permission.PAYMENT_WRITE,
    Permission.EXPENSE_WRITE,
    Permission.RECONCILIATION_READ,
    Permission.RECONCILIATION_WRITE,
    Permission.AI_PROPOSE,
}

# Segregation of duties: accountants prepare reconciliations, admins approve them.
ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset(_VIEWER),
    Role.ACCOUNTANT: frozenset(_ACCOUNTANT),
    Role.ADMIN: frozenset(Permission),
}


def has_permission(role: str, permission: Permission) -> bool:
    """Return whether ``role`` grants ``permission``."""
    return permission in ROLE_PERMISSIONS[Role(role)]
