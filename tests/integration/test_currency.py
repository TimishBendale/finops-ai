"""Foreign-currency invoices, payments, expenses and bank matching."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from decimal import Decimal as D
from pathlib import Path

import pytest

from backend.app.core.errors import BusinessRuleError
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.report_service import ReportService, ReportType
from backend.app.utils.dates import DateRange, today

ROOT = Path(__file__).resolve().parents[2]


def this_year() -> DateRange:
    return DateRange(today().replace(year=today().year - 1), today())


def euro_invoice(tenant, amount="1000.00", rate="1.100000"):
    return tenant.invoice(tenant.customer(), amount, currency="EUR", exchange_rate=rate)


class TestRates:
    def test_base_currency_records_have_rate_one(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "250.00")
        assert (invoice.currency, invoice.exchange_rate, invoice.base_total) == ("USD", 1, D("250.00"))

    def test_foreign_invoice_needs_a_rate(self, tenant):
        with pytest.raises(BusinessRuleError, match="exchange rate"):
            tenant.invoice(tenant.customer(), currency="EUR")

    def test_base_currency_refuses_another_rate(self, tenant):
        with pytest.raises(BusinessRuleError, match="is 1"):
            tenant.invoice(tenant.customer(), currency="USD", exchange_rate="1.2")

    def test_edit_without_currency_keeps_it(self, tenant):
        invoice = euro_invoice(tenant)
        body = {
            "customer_id": invoice.customer_id,
            "issue_date": invoice.issue_date.isoformat(),
            "due_date": invoice.due_date.isoformat(),
            "items": [{"description": "More", "quantity": "2", "unit_price": "1000.00"}],
        }
        edited = tenant.api("PUT", f"/invoices/{invoice.id}", json=body).json()
        assert (edited["currency"], D(edited["base_total"])) == ("EUR", D("2200.00"))


class TestExchangeDifference:
    def test_gain_and_loss_against_the_invoice_rate(self, tenant):
        invoice = euro_invoice(tenant)
        first = tenant.pay(invoice, "400.00", exchange_rate="1.1")
        assert (first.exchange_rate, first.exchange_difference) == (D("1.1"), D("0.00"))
        body = {
            "invoice_id": invoice.id,
            "payment_date": today().isoformat(),
            "amount": "600.00",
            "payment_method": "Bank Transfer",
            "exchange_rate": "1.05",
        }
        second = tenant.api("POST", "/payments", json=body).json()
        assert (D(second["base_amount"]), D(second["exchange_difference"])) == (D("630.00"), D("-30.00"))
        summary = AnalyticsService(tenant.ctx()).summary(this_year())
        assert summary["total_invoiced"] == D("1100.00")
        assert summary["total_received"] == D("1070.00")
        assert summary["exchange_gain_loss"] == D("-30.00")
        assert summary["outstanding_balance"] == D("0.00")

    def test_rounding_of_parts_leaves_nothing_outstanding(self, tenant):
        invoice = euro_invoice(tenant, "100.00", "1.333333")
        for part in ("33.33", "33.33", "33.34"):
            tenant.pay(invoice, part, exchange_rate=invoice.exchange_rate)
        tenant.db.refresh(invoice)
        assert invoice.base_paid == invoice.base_total == D("133.33")


class TestTotals:
    def test_dashboard_and_customer_balance_use_base_amounts(self, tenant):
        customer = tenant.customer()
        tenant.invoice(customer, "100.00")
        tenant.invoice(customer, "100.00", currency="EUR", exchange_rate="2")
        tenant.expense("10.00", currency="EUR", exchange_rate=D("2"))
        summary = AnalyticsService(tenant.ctx()).summary(this_year())
        assert (summary["outstanding_balance"], summary["total_expenses"]) == (D("300.00"), D("20.00"))
        body = tenant.api("GET", f"/customers/{customer.id}").json()
        assert D(body["outstanding_balance"]) == D("300.00")

    def test_report_adds_base_columns_only_when_needed(self, tenant):
        customer = tenant.customer()
        tenant.invoice(customer, "100.00")
        report = ReportService(tenant.ctx()).build(ReportType.INVOICES, this_year())
        assert "currency" not in [c.key for c in report.columns]
        tenant.invoice(customer, "100.00", currency="EUR", exchange_rate="2")
        report = ReportService(tenant.ctx()).build(ReportType.INVOICES, this_year())
        assert report.totals["base_total"] == D("300.00")
        assert "total" not in report.totals


class TestBankMatching:
    HEADER = (
        "Transaction ID,Transaction Date,Description,Amount,Transaction Type,Reference Number,Customer Name,Currency\n"
    )

    def upload(self, tenant, invoice, currency):
        row = (
            f"FX-{invoice.id}-{currency},{today()},Payment,1000.00,Credit,"
            f"{invoice.invoice_number},{invoice.customer_name},{currency}"
        )
        files = {"file": ("bank.csv", (self.HEADER + row).encode(), "text/csv")}
        assert tenant.api("POST", "/reconciliation/import", params={"preview": False}, files=files).status_code == 200
        return tenant.api("POST", "/reconciliation/analyze").json()

    def test_other_currency_is_not_matched(self, tenant):
        invoice = euro_invoice(tenant)
        assert self.upload(tenant, invoice, "USD")["unmatched"] == 1
        transaction = tenant.api("GET", "/reconciliation/transactions").json()["items"][0]
        body = {"bank_transaction_id": transaction["id"], "invoice_id": invoice.id}
        refused = tenant.api("POST", "/reconciliation/match", json=body)
        assert refused.status_code == 422 and "EUR" in refused.text

    def test_approval_of_a_foreign_match_needs_the_rate(self, tenant):
        invoice = euro_invoice(tenant)
        record = self.upload(tenant, invoice, "EUR")["records"][0]
        ids = {"record_ids": [record["id"]]}
        refused = tenant.api("POST", "/reconciliation/approve", json=ids).json()
        assert "exchange rate" in refused["failed"][0]["message"]
        done = tenant.api("POST", "/reconciliation/approve", json=ids | {"exchange_rate": "1.2"}).json()
        assert done["succeeded"] == [record["id"]]
        payment = tenant.api("GET", "/payments", params={"invoice_id": invoice.id}).json()["items"][0]
        assert D(payment["exchange_difference"]) == D("100.00")


class TestDocumentsAndSettings:
    def test_reminder_totals_each_currency(self, tenant):
        customer = tenant.customer()
        tenant.invoice(customer, "100.00", issued=40, due=10)
        tenant.invoice(customer, "50.00", issued=40, due=10, currency="EUR", exchange_rate="2")
        answer = tenant.api("POST", "/ai/chat", json={"message": "Draft a payment reminder"}).text
        assert "€50.00 and $100.00" in answer

    def test_pdf_and_exports_work_for_foreign_records(self, tenant):
        invoice = euro_invoice(tenant)
        payment = tenant.pay(invoice, "1000.00", exchange_rate="1.2")
        for path in (f"/invoices/{invoice.id}/pdf", f"/payments/{payment.id}/receipt", "/invoices/export?format=pdf"):
            assert tenant.api("GET", path).status_code == 200, path

    def test_base_currency_is_locked_once_records_exist(self, tenant):
        current = tenant.api("GET", "/settings").json() | {"contact_email": None}
        assert current["currency_locked"] is False
        tenant.invoice(tenant.customer())
        assert tenant.api("GET", "/settings").json()["currency_locked"] is True
        assert tenant.api("PUT", "/settings", json=current | {"currency_code": "GBP"}).status_code == 409
        assert tenant.api("PUT", "/settings", json=current).status_code == 200


def test_migration_gives_existing_records_the_organization_currency(tmp_path):
    database = tmp_path / "old.db"
    env = os.environ | {"DATABASE_TYPE": "sqlite", "SQLITE_PATH": str(database), "DATABASE_URL": ""}

    def alembic(*args: str) -> None:
        subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, check=True, capture_output=True)  # noqa: S603

    alembic("upgrade", "0002")
    with closing(sqlite3.connect(database)) as connection, connection:
        for table, values in (
            ("organizations", {"id": 1, "name": "Old"}),
            ("organization_settings", {"organization_id": 1, "currency_code": "GBP"}),
            ("expenses", {"organization_id": 1, "amount": 12.5}),
        ):
            # Fill every other required column with a placeholder of a harmless value.
            for _, name, kind, required, default, primary in connection.execute(f"PRAGMA table_info({table})"):
                if required and default is None and not primary and name not in values:
                    values[name] = {"category": "Rent", "payment_method": "Cash", "status": "Pending"}.get(
                        name, "2026-01-01" if "DATE" in kind else 1
                    )
            marks = ",".join("?" * len(values))
            connection.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({marks})", list(values.values()))  # noqa: S608
    alembic("upgrade", "head")
    with closing(sqlite3.connect(database)) as connection:
        row = connection.execute("SELECT currency, exchange_rate, base_amount FROM expenses").fetchone()
    assert row == ("GBP", 1, 12.5)
    alembic("downgrade", "0002")
    alembic("upgrade", "head")
