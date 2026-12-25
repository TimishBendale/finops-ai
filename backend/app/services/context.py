"""Request context: who is acting, for which organization, on which session."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.errors import BusinessRuleError, PermissionDenied
from backend.app.core.permissions import Permission, has_permission
from backend.app.models import AuditLog, Notification, OrganizationSettings, User
from backend.app.utils.money import money


@dataclass
class RequestContext:
    """Passed to every service so permissions and tenancy travel together."""

    db: Session
    user: User
    settings: Settings
    ip_address: str = ""

    @property
    def org_id(self) -> int:
        """Organization of the authenticated user; never taken from client input."""
        return self.user.organization_id

    @property
    def org_settings(self) -> OrganizationSettings:
        """Preferences of the current organization."""
        return self.user.organization.settings

    def can(self, permission: Permission) -> bool:
        """Whether the user holds ``permission``."""
        return has_permission(self.user.role, permission)

    def require(self, permission: Permission) -> None:
        """Raise ``PermissionDenied`` unless the user holds ``permission``."""
        if not self.can(permission):
            raise PermissionDenied(f"Your role ({self.user.role}) does not allow this action ({permission.value}).")

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Commit on success, roll everything back on any error."""
        try:
            yield self.db
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def audit(self, action: str, entity_type: str, entity_id: int | None = None, **details) -> None:
        """Add an audit row to the *current* transaction."""
        self.db.add(
            AuditLog(
                organization_id=self.org_id,
                user_id=self.user.id,
                user_email=self.user.email,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details={k: v if isinstance(v, (int, bool, list)) else str(v) for k, v in details.items()},
                ip_address=self.ip_address,
            )
        )

    def notify(self, category: str, title: str, message: str) -> None:
        """Add an in-app notification to the current transaction."""
        self.db.add(Notification(organization_id=self.org_id, category=category, title=title, message=message[:1000]))

    @property
    def base_currency(self) -> str:
        """Currency of every total and report."""
        return self.org_settings.currency_code

    def exchange(self, currency: str | None, rate: Decimal | None) -> tuple[str, Decimal]:
        """Validate a record's currency and its rate into the base currency."""
        code = currency or self.base_currency
        if code == self.base_currency:
            if rate not in (None, 1):
                raise BusinessRuleError(f"The exchange rate of a {code} record is 1.")
            return code, Decimal("1")
        if rate is None:
            raise BusinessRuleError(f"Enter the exchange rate: how many {self.base_currency} is 1 {code} worth.")
        return code, rate

    def format_money(self, value: object, currency: str | None = None) -> str:
        """Format an amount, by default in the organization's currency."""
        amount = money(value)
        code = currency or self.base_currency
        symbol = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}.get(code, f"{code} ")
        return f"{'-' if amount < 0 else ''}{symbol}{abs(amount):,.2f}"
