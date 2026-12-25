"""Worked examples with results calculated by hand, compared on every output channel."""

import io
import re
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy import func, select

from backend.app.models import Invoice, Payment
from backend.app.utils.dates import today


def make_invoice(tenant, items, **extra):
    customer = extra.pop("customer", None) or tenant.customer()
    body = {
        "customer_id": customer.id,
        "issue_date": extra.pop("issued", today()).isoformat(),
        "due_date": extra.pop("due", today() + timedelta(days=30)).isoformat(),
        "items": [{"description": f"Item {q} x {p}", "quantity": q, "unit_price": p} for q, p in items],
    } | extra
    response = tenant.api("POST", "/invoices", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def make_payment(tenant, invoice_id, amount, reference=""):
    body = {
        "invoice_id": invoice_id,
        "payment_date": today().isoformat(),
        "amount": amount,
        "payment_method": "Bank Transfer",
        "transaction_reference": reference,
    }
    return tenant.api("POST", "/payments", json=body)


def amounts(text: str) -> set[D]:
    return {D(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.\d\d", text)}


def pdf_text(content: bytes) -> str:
    return "".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


def excel_numbers(content: bytes) -> set[D]:
    book = load_workbook(io.BytesIO(content))
    cells = (c.value for sheet in book for row in sheet.iter_rows() for c in row)
    return {D(str(v)).quantize(D("0.01")) for v in cells if isinstance(v, (int, float)) and not isinstance(v, bool)}


def ask(tenant, message: str) -> str:
    return tenant.api("POST", "/ai/chat", json={"message": message}).json()["answer"]


def test_example_1_is_the_same_everywhere(tenant):
    """2 x 100 + 3 x 50 = 350; 10% off = 35; 8% tax on 315 = 25.20; total 340.20; 100 paid."""
    customer = tenant.customer("Northwind Example")
    invoice = make_invoice(tenant, [("2", "100.00"), ("3", "50.00")], discount="35.00", tax_rate="8", customer=customer)
    assert make_payment(tenant, invoice["id"], "100.00", "EX-1").status_code == 201

    row = tenant.db.scalar(select(Invoice).where(Invoice.id == invoice["id"]))
    assert (row.subtotal, row.discount, row.tax_amount, row.total_amount) == (
        D("350.00"),
        D("35.00"),
        D("25.20"),
        D("340.20"),
    )
    paid = tenant.db.scalar(select(func.sum(Payment.amount)).where(Payment.invoice_id == row.id))
    assert (paid, row.balance) == (D("100.00"), D("240.20"))

    detail = tenant.api("GET", f"/invoices/{row.id}").json()
    assert (D(detail["balance"]), detail["status"]) == (D("240.20"), "Partially Paid")
    summary = tenant.api("GET", "/dashboard/summary").json()
    assert D(str(summary["total_invoiced"])) == D("340.20")
    assert D(str(summary["outstanding_balance"])) == D("240.20")
    assert D("240.20") in amounts(ask(tenant, "What is my total outstanding balance?"))
    assert D("240.20") in amounts(ask(tenant, "How much does Northwind Example owe?"))
    assert {D("350.00"), D("35.00"), D("25.20"), D("340.20"), D("240.20")} <= amounts(
        pdf_text(tenant.api("GET", f"/invoices/{row.id}/pdf").content)
    )
    assert D("240.20") in excel_numbers(tenant.api("GET", "/reports/aging?format=xlsx").content)
    assert D("240.20") in amounts(pdf_text(tenant.api("GET", "/reports/aging?format=pdf").content))
    assert D("240.20") in amounts(tenant.api("GET", "/reports/aging?format=csv").text)


def test_example_2_cash_position(tenant):
    """Opening 5,000 + 10,000 received - 4,500 spent = 10,500."""
    tenant.settings.opening_cash_balance = D("5000.00")
    tenant.db.commit()
    make_payment(tenant, make_invoice(tenant, [("1", "10000.00")])["id"], "10000.00")
    tenant.expense("4500.00")
    summary = tenant.api("GET", "/dashboard/summary").json()
    assert D(str(summary["net_cash_flow"])) == D("5500.00")
    forecast = tenant.api("POST", "/ai/forecast", json={}).json()
    assert D(str(forecast["opening_balance"])) == D("10500.00")
    assert D("5500.00") in amounts(ask(tenant, "What is my net cash flow?"))
    for fmt, read in (("xlsx", excel_numbers), ("pdf", lambda c: amounts(pdf_text(c)))):
        content = tenant.api("GET", f"/reports/cash-flow?format={fmt}").content
        assert D("5500.00") in read(content), fmt


def test_one_cent_invoice(tenant):
    invoice = make_invoice(tenant, [("1", "0.01")])
    assert make_payment(tenant, invoice["id"], "0.02").status_code in (409, 422)
    assert make_payment(tenant, invoice["id"], "0.01").status_code == 201
    detail = tenant.api("GET", f"/invoices/{invoice['id']}").json()
    assert (D(detail["balance"]), detail["status"]) == (D("0.00"), "Paid")


@pytest.mark.parametrize(
    ("items", "discount", "rate", "tax", "total"),
    [
        ([("3", "33.33")], "0", "7.5", "7.50", "107.49"),  # 99.99 x 7.5% = 7.49925
        ([("1", "0.10")], "0", "5", "0.01", "0.11"),  # 0.005 rounds up
        ([("0.33", "9.99")], "0", "0", "0.00", "3.30"),  # 3.2967
        ([("1", "100.00")], "100.00", "8", "0.00", "0.00"),
        ([("1", "100.00")], "0", "100", "100.00", "200.00"),
        ([("1", "9999999999.99")], "0", "8", "800000000.00", "10799999999.99"),
    ],
)
def test_rounding_and_extremes(tenant, items, discount, rate, tax, total):
    body = {
        "customer_id": tenant.customer().id,
        "issue_date": today().isoformat(),
        "due_date": today().isoformat(),
        "items": [{"description": "x", "quantity": q, "unit_price": p} for q, p in items],
        "discount": discount,
        "tax_rate": rate,
    }
    response = tenant.api("POST", "/invoices", json=body)
    if D(total) == 0:
        # Nothing is owed, so it is settled at once and has no payment to learn a behaviour from.
        assert (response.json()["status"], response.json()["balance"]) == ("Paid", "0.00")
        assert tenant.api("GET", "/collections/behaviour").status_code == 200
        assert tenant.api("GET", "/dashboard/health").status_code == 200
    invoice = response.json()
    assert (D(invoice["tax_amount"]), D(invoice["total_amount"])) == (D(tax), D(total))


@pytest.mark.parametrize(("late", "bucket"), [(0, 0), (1, 1), (30, 1), (31, 2), (60, 2), (61, 3), (90, 3), (91, 4)])
def test_partially_paid_invoice_ages_by_its_balance(tenant, late, bucket):
    invoice = tenant.invoice(tenant.customer(), "1000.00", issued=120, due=late)
    tenant.pay(invoice, "400.00")
    detail = tenant.api("GET", f"/invoices/{invoice.id}").json()
    assert detail["days_overdue"] == late
    assert detail["status"] == ("Overdue" if late else "Partially Paid")
    summary = tenant.api("GET", "/dashboard/summary").json()
    assert D(str(summary["overdue_amount"])) == (D("600.00") if late else D("0"))
    buckets = tenant.api("GET", "/dashboard/analytics").json()["aging"]
    values = [D(str(b["amount"])) for b in buckets]
    assert values == [D("600.00") if i == bucket else D("0") for i in range(5)]


def test_leap_day_and_year_end(tenant):
    leap = make_invoice(tenant, [("1", "10.00")], issued=date(2024, 2, 29), due=date(2024, 3, 1))
    make_invoice(tenant, [("1", "20.00")], issued=date(2024, 12, 31), due=date(2025, 1, 1))
    make_invoice(tenant, [("1", "40.00")], issued=date(2025, 1, 1), due=date(2025, 1, 1))
    assert leap["days_overdue"] == (today() - date(2024, 3, 1)).days

    def invoiced(start, end):
        path = f"/dashboard/summary?period=custom&start_date={start}&end_date={end}"
        response = tenant.api("GET", path)
        assert response.status_code == 200, response.text
        return D(str(response.json()["total_invoiced"]))

    assert invoiced("2024-02-29", "2024-02-29") == 10
    assert invoiced("2024-01-01", "2024-12-31") == 30
    assert invoiced("2025-01-01", "2025-12-31") == 40
    assert (
        tenant.api("GET", "/dashboard/summary?period=custom&start_date=2023-02-29&end_date=2023-03-01").status_code
        == 422
    )


def test_cancelled_invoice_counts_nowhere(tenant):
    invoice = make_invoice(tenant, [("1", "500.00")])
    assert tenant.api("POST", f"/invoices/{invoice['id']}/cancel").status_code == 200
    summary = tenant.api("GET", "/dashboard/summary").json()
    assert {D(str(summary[k])) for k in ("total_invoiced", "outstanding_balance", "overdue_amount")} == {D("0")}
    assert make_payment(tenant, invoice["id"], "1.00").status_code == 409


def test_payment_sequence_from_the_brief(tenant):
    """1,000 -> pay 400 -> 600 left -> pay 600 -> 0; everything else is refused and changes nothing."""
    invoice = make_invoice(tenant, [("1", "1000.00")])

    def balance():
        return D(tenant.api("GET", f"/invoices/{invoice['id']}").json()["balance"])

    for bad in ("0", "-5", "1000.01", "1.001", "abc"):
        assert make_payment(tenant, invoice["id"], bad).status_code in (409, 422)
        assert balance() == 1000
    assert make_payment(tenant, invoice["id"], "400.00", "SEQ-1").status_code == 201
    assert balance() == 600
    assert make_payment(tenant, invoice["id"], "100.00", "SEQ-1").status_code == 409
    assert balance() == 600
    assert make_payment(tenant, invoice["id"], "600.00", "SEQ-2").status_code == 201
    assert balance() == 0
    assert make_payment(tenant, invoice["id"], "0.01", "SEQ-3").status_code == 409
    assert tenant.api("GET", "/payments").json()["total"] == 2


def test_an_empty_organization_works_everywhere(tenant):
    """No records and zero denominators: every read and every export still answers."""
    for path in ("summary", "analytics", "cash-flow", "health"):
        assert tenant.api("GET", f"/dashboard/{path}").status_code == 200
    for path in ("/collections/priorities", "/collections/behaviour", "/expenses/analysis"):
        assert tenant.api("GET", path).status_code == 200
    for path in ("customers", "invoices", "payments", "expenses"):
        for fmt in ("csv", "xlsx", "pdf"):
            assert tenant.api("GET", f"/{path}/export?format={fmt}").status_code == 200, (path, fmt)
    for question in (
        "What is my total outstanding balance?",
        "Which invoices are overdue?",
        "What were my biggest expenses?",
        "Forecast my cash flow",
        "Which customers should I contact first?",
        "Give me a complete financial overview",
    ):
        answer = ask(tenant, question)
        assert answer
        assert not re.search(r"\b(nan|none|inf)\b", answer.lower())
