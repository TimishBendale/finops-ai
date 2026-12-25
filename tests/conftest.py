"""Shared fixtures.

Tests never touch the development database. By default they use a temporary
SQLite file. With RUN_MSSQL_TESTS=1 the same suite runs on SQL Server in a
dedicated database whose name must end in "_Test".
"""

from __future__ import annotations

import os
import secrets
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

USE_MSSQL = os.environ.get("RUN_MSSQL_TESTS") == "1"
_TEMP = tempfile.TemporaryDirectory(prefix="finops-tests-", ignore_cleanup_errors=True)

# Set before the application is imported; environment variables win over .env.
os.environ.update(
    APP_ENV="test",
    DATABASE_TYPE="mssql" if USE_MSSQL else "sqlite",
    DB_NAME=os.environ.get("TEST_DB_NAME", "FinOpsAI_Test"),
    SQLITE_PATH=str(Path(_TEMP.name) / "test.db"),
    JWT_SECRET_KEY=secrets.token_urlsafe(48),
    BCRYPT_ROUNDS="4",
    AI_MODE="demo",
    GEMINI_API_KEY="",
    OPENAI_API_KEY="",
    LOG_LEVEL="ERROR",
    SEED_DEMO_DATA="no",
)

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.core.config import get_settings
from backend.app.core.permissions import Role
from backend.app.core.security import hash_password
from backend.app.database.base import Base
from backend.app.database.connection import ensure_mssql_database, get_engine
from backend.app.database.migrate import upgrade_to_head
from backend.app.database.session import new_session
from backend.app.main import app
from backend.app.models import (
    BankTransaction,
    Customer,
    Expense,
    Invoice,
    Organization,
    OrganizationSettings,
    Payment,
    User,
)
from backend.app.schemas.finance import InvoiceIn, PaymentIn
from backend.app.services.context import RequestContext
from backend.app.services.invoice_service import InvoiceService
from backend.app.services.payment_service import PaymentService
from backend.app.utils.dates import today

# Browser tests start their own servers, so they only run on request.
collect_ignore = [] if os.environ.get("RUN_E2E") == "1" else ["e2e"]

PASSWORD = "Str0ng-Passw0rd"
_HASH = hash_password(PASSWORD, 4)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip SQL Server specific tests unless requested."""
    if not USE_MSSQL:
        skip = pytest.mark.skip(reason="set RUN_MSSQL_TESTS=1 to run SQL Server tests")
        for item in items:
            if "mssql" in item.keywords:
                item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    """Create the schema through the real Alembic migration."""
    settings = get_settings()
    if USE_MSSQL:
        if not settings.db_name.endswith("_Test"):
            pytest.exit("Refusing to run: the test database name must end in _Test.")
        ensure_mssql_database(settings)
        engine = get_engine()
        Base.metadata.drop_all(engine)
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    upgrade_to_head()
    yield
    get_engine().dispose()


@pytest.fixture
def db() -> Iterator[Session]:
    """A session that is always closed."""
    session = new_session()
    yield session
    session.rollback()
    session.close()


@pytest.fixture(scope="session")
def client() -> Iterator[TestClient]:
    """In-process HTTP client."""
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@dataclass
class Tenant:
    """An isolated organization with one user per role, plus record factories."""

    db: Session
    client: TestClient
    org: Organization
    settings: OrganizationSettings
    users: dict[Role, User]
    tokens: dict[Role, str] = field(default_factory=dict)

    def ctx(self, role: Role = Role.ADMIN) -> RequestContext:
        return RequestContext(self.db, self.users[role], get_settings(), "test")

    def headers(self, role: Role = Role.ADMIN) -> dict[str, str]:
        if role not in self.tokens:
            body = {"email": self.users[role].email, "password": PASSWORD}
            response = self.client.post("/api/v1/auth/login", json=body)
            assert response.status_code == 200, response.text
            self.tokens[role] = response.json()["access_token"]
        return {"Authorization": f"Bearer {self.tokens[role]}"}

    def api(self, method: str, path: str, role: Role = Role.ADMIN, **options):
        headers = self.headers(role) | options.pop("headers", {})
        return self.client.request(method, f"/api/v1{path}", headers=headers, **options)

    def customer(self, company: str | None = None, **values) -> Customer:
        company = company or f"Company {uuid.uuid4().hex[:8]}"
        row = Customer(
            organization_id=self.org.id,
            company_name=company,
            customer_name=values.pop("customer_name", "Test Contact"),
            email=values.pop("email", f"{uuid.uuid4().hex[:10]}@example.com"),
            **values,
        )
        self.db.add(row)
        self.db.commit()
        return row

    def invoice(
        self, customer: Customer, amount: str = "1000.00", issued: int = 10, due: int = -20, **extra
    ) -> Invoice:
        """Issue an invoice ``issued`` days ago that is ``due`` days late (negative: not yet due)."""
        data = InvoiceIn(
            customer_id=customer.id,
            issue_date=today() - timedelta(days=max(issued, due)),
            due_date=today() - timedelta(days=due),
            items=[{"description": "Service", "quantity": "1", "unit_price": amount}],
            **extra,
        )
        return InvoiceService(self.ctx()).create(data)

    def pay(self, invoice: Invoice, amount: str, days_ago: int = 0, reference: str = "", **extra) -> Payment:
        data = PaymentIn(
            invoice_id=invoice.id,
            payment_date=today() - timedelta(days=days_ago),
            amount=amount,
            payment_method=extra.pop("method", "Bank Transfer"),
            transaction_reference=reference,
            exchange_rate=extra.pop("exchange_rate", None),
        )
        return PaymentService(self.ctx()).record(data, **extra)

    def expense(
        self, amount: str, days_ago: int = 0, category: str = "Rent", vendor: str = "Vendor", **extra
    ) -> Expense:
        row = Expense(
            organization_id=self.org.id,
            expense_date=extra.pop("when", today() - timedelta(days=days_ago)),
            category=category,
            vendor=vendor,
            amount=Decimal(amount),
            payment_method="Bank Transfer",
            **extra,
        )
        self.db.add(row)
        self.db.commit()
        return row

    def bank(
        self, amount: str, reference: str = "", party: str = "", kind: str = "Credit", days_ago: int = 0, **extra
    ) -> BankTransaction:
        row = BankTransaction(
            organization_id=self.org.id,
            external_id=extra.pop("external_id", f"T-{uuid.uuid4().hex[:10]}"),
            transaction_date=today() - timedelta(days=days_ago),
            amount=Decimal(amount),
            transaction_type=kind,
            reference_number=reference,
            customer_name=party,
            description=extra.pop("description", ""),
        )
        self.db.add(row)
        self.db.commit()
        return row


def make_tenant(db: Session, client: TestClient) -> Tenant:
    """Create an organization with an admin, an accountant and a viewer."""
    token = uuid.uuid4().hex[:10]
    org = Organization(name=f"Org {token}")
    db.add(org)
    db.flush()
    settings = OrganizationSettings(organization_id=org.id, invite_code=f"invite-{token}")
    db.add(settings)
    users = {
        role: User(
            organization_id=org.id,
            email=f"{role.value.lower()}-{token}@example.com",
            full_name=f"{role.value.title()} User",
            hashed_password=_HASH,
            role=role.value,
        )
        for role in Role
    }
    db.add_all(users.values())
    db.commit()
    return Tenant(db, client, org, settings, users)


@pytest.fixture
def tenant(db: Session, client: TestClient) -> Tenant:
    """The organization under test."""
    return make_tenant(db, client)


@pytest.fixture
def other(db: Session, client: TestClient) -> Tenant:
    """A second organization, for isolation tests."""
    return make_tenant(db, client)
