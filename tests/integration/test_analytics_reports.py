"""Dashboard figures, anomalies, forecasting and report files."""

import io
from datetime import timedelta
from decimal import Decimal as D

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from backend.app.core.permissions import Role
from backend.app.models import Invoice
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.anomaly_service import AnomalyService
from backend.app.services.forecast_service import ForecastService
from backend.app.utils.dates import add_months, today


@pytest.fixture
def books(tenant):
    """A small set of books with known totals."""
    acme, zen = tenant.customer("Acme Ltd"), tenant.customer("Zen GmbH")
    paid = tenant.invoice(acme, "1000.00", issued=20)
    tenant.pay(paid, "1000.00", days_ago=2)
    partial = tenant.invoice(acme, "500.00", issued=60, due=45)
    tenant.pay(partial, "200.00", days_ago=1, method="Cash")
    tenant.invoice(zen, "300.00", issued=5, due=-25)
    cancelled = tenant.invoice(zen, "9999.00")
    tenant.api("POST", f"/invoices/{cancelled.id}/cancel")
    tenant.invoice(zen, "7777.00", is_draft=True)
    tenant.expense("400.00", days_ago=3)
    return tenant


class TestDashboard:
    def test_summary(self, books):
        data = books.api("GET", "/dashboard/summary", params={"period": "last_90_days"}).json()
        expected = {
            "total_invoiced": 1800,
            "total_received": 1200,
            "outstanding_balance": 600,
            "overdue_amount": 300,
            "overdue_invoices": 1,
            "total_expenses": 400,
            "net_cash_flow": 800,
            "collection_rate": 66.7,
            "active_customers": 2,
        }
        assert {k: data[k] for k in expected} == expected

    def test_custom_range_and_errors(self, books):
        params = {"start_date": today().isoformat(), "end_date": today().isoformat()}
        assert books.api("GET", "/dashboard/summary", params=params).json()["total_received"] == 0
        assert books.api("GET", "/dashboard/summary", params={"period": "custom"}).status_code == 422

    def test_comparison_needs_history(self, books):
        """The oldest record is 60 days old, so only short ranges have a full previous period."""

        def comparable(period):
            data = books.api("GET", "/dashboard/summary", params={"period": period}).json()
            return data["previous"]["is_comparable"]

        assert comparable("last_30_days") is True
        assert comparable("last_90_days") is False

    def test_monthly_cash_flow_adds_up(self, books):
        months = books.api("GET", "/dashboard/cash-flow").json()["months"]
        assert len(months) == 12
        assert sum(m["inflow"] for m in months) == 1200
        assert sum(m["net"] for m in months) == 800

    def test_analytics(self, books):
        data = books.api("GET", "/dashboard/analytics").json()
        assert {r["status"]: r["count"] for r in data["status_distribution"]} == {
            "Paid": 1,
            "Overdue": 1,
            "Pending": 1,
            "Cancelled": 1,
            "Draft": 1,
        }
        assert [r["customer"] for r in data["top_customers"]] == ["Acme Ltd", "Zen GmbH"]
        assert {r["bucket"]: r["amount"] for r in data["aging"]}["31-60 days"] == 300
        assert {r["method"] for r in data["payment_methods"]} == {"Bank Transfer", "Cash"}
        assert len(data["recent_transactions"]) == 3


class TestExpenseChanges:
    def test_flags_categories_that_rose(self, tenant):
        for n, amount in ((1, "200.00"), (2, "100.00"), (3, "100.00"), (4, "100.00")):
            tenant.expense(amount, when=add_months(today(), -n), category="Marketing")
            tenant.expense("50.00", when=add_months(today(), -n), category="Rent")
        rows = {r["category"]: r for r in AnalyticsService(tenant.ctx()).expense_changes()["categories"]}
        assert rows["Marketing"]["significant"] and rows["Marketing"]["change_pct"] == 100
        assert not rows["Rent"]["significant"]


class TestAnomalies:
    def test_duplicate_payments(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "1000.00")
        tenant.pay(invoice, "100.00", days_ago=3)
        tenant.pay(invoice, "100.00", days_ago=1)
        tenant.pay(invoice, "55.00")
        flags = AnomalyService(tenant.ctx()).duplicate_payments()
        assert len(flags) == 1 and flags[0]["severity"] == "High"

    def test_large_values_duplicates_and_disclaimer(self, tenant):
        customer = tenant.customer()
        for n in range(8):
            tenant.pay(tenant.invoice(customer, f"{100 + n}.00"), f"{100 + n}.00", days_ago=n)
            tenant.expense(f"{200 + n}.00", days_ago=n * 7)
        tenant.pay(tenant.invoice(customer, "9000.00"), "9000.00")
        tenant.expense("5000.00")
        tenant.expense("5000.00")
        result = tenant.api("POST", "/ai/anomalies").json()
        kinds = {f["type"] for f in result["flags"]}
        assert {"Unusually large payment", "Unusually high expense", "Possible duplicate expense"} <= kinds
        assert "not proof" in result["disclaimer"]

    def test_inconsistent_invoice(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "100.00")
        assert AnomalyService(tenant.ctx()).inconsistent_records() == []
        tenant.db.get(Invoice, invoice.id).amount_paid = D(50)  # simulate damage outside the services
        tenant.db.commit()
        flags = AnomalyService(tenant.ctx()).inconsistent_records()
        assert "payments add up to" in flags[0]["reason"]


class TestForecastService:
    def test_position_and_explanations(self, books):
        books.settings.opening_cash_balance = D(1000)
        books.db.commit()
        service = ForecastService(books.ctx())
        assert service.cash_position() == 1800
        assert {r.balance for r in service.inputs().receivables} == {D(300)}
        data = books.api("POST", "/ai/forecast", Role.VIEWER, json={"horizon_days": 90}).json()
        assert len(data["series"]) == 90
        assert data["assumptions"] and "not a guarantee" in data["limitations"][0]
        assert books.api("POST", "/ai/forecast", json={"horizon_days": 91}).status_code == 422

    def test_empty_books(self, tenant):
        assert ForecastService(tenant.ctx()).forecast(30)["closing_balance"] == 0


REPORTS = [
    "invoices",
    "payments",
    "outstanding",
    "aging",
    "cash-flow",
    "income-expense",
    "expenses",
    "reconciliation",
    "performance",
]


class TestReports:
    @pytest.mark.parametrize("kind", REPORTS)
    def test_every_report_in_every_format(self, books, kind):
        assert books.api("GET", f"/reports/{kind}").json()["organization"] == books.org.name
        pdf = books.api("GET", f"/reports/{kind}", params={"format": "pdf"}).content
        text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
        assert books.org.name in text and "Page 1 of" in text and "Generated" in text
        sheet = load_workbook(
            io.BytesIO(books.api("GET", f"/reports/{kind}", params={"format": "xlsx"}).content)
        ).active
        assert sheet["A1"].value == books.org.name
        csv = books.api("GET", f"/reports/{kind}", params={"format": "csv"})
        assert csv.headers["content-type"].startswith("text/csv")

    def test_totals_exclude_drafts_and_cancelled(self, books):
        totals = books.api("GET", "/reports/invoices").json()["totals"]
        assert totals == {"total": 1800, "paid": 1200, "balance": 600}
        assert books.api("GET", "/reports/aging").json()["totals"]["total"] == 600

    def test_customer_statement_running_balance(self, tenant):
        customer = tenant.customer()
        old = tenant.invoice(customer, "100.00", issued=50)
        tenant.pay(old, "40.00", days_ago=5)
        params = {
            "customer_id": customer.id,
            "start_date": (today() - timedelta(days=10)).isoformat(),
            "end_date": today().isoformat(),
        }
        report = tenant.api("GET", "/reports/customer-statement", params=params).json()
        assert {s["label"]: s["value"] for s in report["summary"]} == {"Opening balance": 100, "Closing balance": 60}
        assert [r["type"] for r in report["rows"]] == ["Payment"]
        assert tenant.api("GET", "/reports/customer-statement").status_code == 422

    def test_long_pdf_has_page_numbers(self, tenant):
        for n in range(90):
            tenant.expense("1.00", days_ago=n)
        pdf = tenant.api("GET", "/reports/expenses", params={"format": "pdf"}).content
        reader = PdfReader(io.BytesIO(pdf))
        assert len(reader.pages) > 1
        assert f"Page 2 of {len(reader.pages)}" in reader.pages[1].extract_text()

    @pytest.mark.parametrize("path", ["customers", "invoices", "payments", "expenses"])
    def test_list_exports(self, books, path):
        for fmt in ("csv", "xlsx", "pdf"):
            assert books.api("GET", f"/{path}/export", params={"format": fmt}).status_code == 200

    def test_formula_injection_is_neutralised(self, tenant):
        tenant.customer('=HYPERLINK("http://evil","x")')
        csv = tenant.api("GET", "/customers/export", params={"format": "csv"}).text
        assert "'=HYPERLINK" in csv
        book = load_workbook(io.BytesIO(tenant.api("GET", "/customers/export", params={"format": "xlsx"}).content))
        cells = [c for row in book.active.iter_rows() for c in row if c.value and "HYPERLINK" in str(c.value)]
        assert cells and all(c.data_type == "s" for c in cells)
