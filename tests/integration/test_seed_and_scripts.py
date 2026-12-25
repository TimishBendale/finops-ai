"""Demo data, initialisation scripts and SQL Server specifics."""

from decimal import Decimal as D

import pytest
from sqlalchemy import func, inspect, select

from backend.app.core.config import Settings, get_settings
from backend.app.core.permissions import Role
from backend.app.core.security import verify_password
from backend.app.database.base import Base
from backend.app.database.connection import get_engine, verify_connection
from backend.app.models import BankTransaction, Customer, Expense, Invoice, InvoiceItem, Payment, User
from backend.app.schemas.auth import UserCreate
from backend.app.services.anomaly_service import AnomalyService
from backend.app.services.context import RequestContext
from backend.app.utils.dates import add_months, today
from scripts.create_admin import create_organization
from scripts.seed_data import seed, sync_demo_passwords


@pytest.fixture(scope="module")
def demo_settings() -> Settings:
    passwords = {f"demo_{r}_password": f"Demo-Pass-{r}-1" for r in ("admin", "accountant", "viewer")}
    return get_settings().model_copy(update=passwords)


def test_seed_is_complete_consistent_and_idempotent(db, demo_settings):
    assert seed(db, demo_settings) is True
    assert seed(db, demo_settings) is False
    admin = db.scalar(select(User).where(User.email == "admin@demo.example.com"))
    org = admin.organization_id
    assert verify_password("Demo-Pass-admin-1", admin.hashed_password)

    def count(model):
        return db.scalar(select(func.count()).where(model.organization_id == org))

    assert count(User) == 3 and count(Customer) == 25
    assert count(Invoice) >= 150 and count(Payment) >= 100
    assert count(Expense) >= 75 and count(BankTransaction) >= 50
    items = db.scalar(select(func.count()).select_from(InvoiceItem).join(Invoice).where(Invoice.organization_id == org))
    assert items >= 300
    assert db.scalar(select(func.min(Invoice.issue_date)).where(Invoice.organization_id == org)) < add_months(
        today(), -11
    )
    states = set(db.scalars(select(Invoice.payment_state).where(Invoice.organization_id == org)))
    assert states == {"Draft", "Pending", "Partially Paid", "Paid", "Cancelled"}
    bank = set(db.scalars(select(BankTransaction.status).where(BankTransaction.organization_id == org)))
    assert {"Matched", "Suggested", "Unmatched", "Duplicate"} <= bank

    anomalies = AnomalyService(RequestContext(db, admin, demo_settings))
    assert anomalies.inconsistent_records() == []
    assert anomalies.duplicate_payments()

    changed = demo_settings.model_copy(update={"demo_admin_password": "Changed-Pass-1"})
    assert sync_demo_passwords(db, changed) == 3
    assert verify_password("Changed-Pass-1", admin.hashed_password)


def test_seed_refuses_production(db, demo_settings):
    production = demo_settings.model_copy(update={"app_env": "production"})
    with pytest.raises(RuntimeError):
        seed(db, production)
    with pytest.raises(RuntimeError):
        sync_demo_passwords(db, production)


def test_create_admin(db):
    data = UserCreate(email="owner@fresh-company.com", full_name="Owner", password="Str0ng-Enough", role=Role.ADMIN)
    org = create_organization(db, "Fresh Company", data, 4)
    assert db.scalar(select(User).where(User.organization_id == org.id)).role == "ADMIN"


def test_migration_matches_the_models():
    inspector = inspect(get_engine())
    assert set(Base.metadata.tables) <= set(inspector.get_table_names())
    for name, table in Base.metadata.tables.items():
        assert {c["name"] for c in inspector.get_columns(name)} == set(table.columns.keys())


def test_verify_connection():
    assert "SQL" in verify_connection(get_settings())


@pytest.mark.mssql
def test_money_is_decimal_18_2_on_sql_server():
    columns = {c["name"]: c["type"] for c in inspect(get_engine()).get_columns("invoices")}
    assert (columns["total_amount"].precision, columns["total_amount"].scale) == (18, 2)


@pytest.mark.mssql
def test_large_amounts_are_exact_on_sql_server(tenant):
    invoice = tenant.invoice(tenant.customer(), "9999999999999.99")
    tenant.db.expire_all()
    assert tenant.db.get(Invoice, invoice.id).total_amount == D("9999999999999.99")
