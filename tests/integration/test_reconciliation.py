"""CSV import, matching rules and approvals."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from backend.app.core.errors import BusinessRuleError, PayloadTooLarge
from backend.app.core.permissions import Role
from backend.app.models import BankTransaction, Payment
from backend.app.services.reconciliation_service import parse_bank_csv
from backend.app.utils.dates import today

HEADER = "Transaction ID,Transaction Date,Description,Amount,Transaction Type,Reference Number,Customer Name\n"


def csv(*rows: str) -> bytes:
    return (HEADER + "\n".join(rows)).encode()


def upload(tenant, content: bytes, preview=False, name="bank.csv", role=Role.ACCOUNTANT):
    return tenant.api(
        "POST", "/reconciliation/import", role, params={"preview": preview}, files={"file": (name, content, "text/csv")}
    )


class TestCsvValidation:
    def test_good_row(self):
        rows, errors, total = parse_bank_csv(csv('T1,2026-01-02,Hi,"1,250.50",credit,R1,Acme'), 10_000)
        assert (errors, total) == ([], 1)
        assert (rows[0]["amount"], rows[0]["transaction_type"]) == (D("1250.50"), "Credit")

    def test_negative_debit_is_accepted(self):
        assert parse_bank_csv(csv("T1,2026-01-02,,-5,Debit,,"), 10_000)[0][0]["amount"] == 5

    @pytest.mark.parametrize(
        ("row", "message"),
        [
            (",2026-01-02,,1,Credit,,", "ID is empty"),
            ("T1,02/01/2026,,1,Credit,,", "YYYY-MM-DD"),
            ("T1,2999-01-02,,1,Credit,,", "future"),
            ("T1,2026-01-02,,abc,Credit,,", "not a number"),
            ("T1,2026-01-02,,NaN,Credit,,", "not a number"),
            ("T1,2026-01-02,,-1,Credit,,", "greater than zero"),
            ("T1,2026-01-02,,1.001,Credit,,", "two decimals"),
            ("T1,2026-01-02,,1,Refund,,", "Refund"),
        ],
    )
    def test_bad_rows_are_reported_with_line_numbers(self, row, message):
        rows, errors, _ = parse_bank_csv(csv(row), 10_000)
        assert rows == []
        assert errors[0]["row"] == 2 and message in errors[0]["message"]

    def test_repeated_id_in_file(self):
        rows, errors, _ = parse_bank_csv(csv("T1,2026-01-02,,1,Credit,,", "T1,2026-01-02,,1,Credit,,"), 10_000)
        assert len(rows) == len(errors) == 1

    @pytest.mark.parametrize("content", [b"a,b\n1,2", HEADER.encode(), b"\xff\xfe\x00", b"a\x00b"])
    def test_bad_files(self, content):
        with pytest.raises(BusinessRuleError):
            parse_bank_csv(content, 10_000)

    def test_size_limit(self):
        with pytest.raises(PayloadTooLarge):
            parse_bank_csv(b"x" * 11, 10)


class TestImport:
    ROWS = csv("A1,2026-01-02,One,10,Credit,,", "A2,2026-01-03,Two,20,Debit,,")

    def test_preview_stores_nothing_and_reimport_adds_nothing(self, tenant):
        assert upload(tenant, self.ROWS, preview=True).json()["imported"] == 0
        assert tenant.api("GET", "/reconciliation/transactions").json()["total"] == 0
        assert upload(tenant, self.ROWS).json()["imported"] == 2
        again = upload(tenant, self.ROWS).json()
        assert (again["imported"], again["duplicates"]) == (0, 2)

    def test_same_ids_in_another_organization(self, tenant, other):
        assert upload(tenant, self.ROWS).json()["imported"] == upload(other, self.ROWS).json()["imported"] == 2

    def test_rejections(self, tenant):
        assert upload(tenant, self.ROWS, name="bank.xlsx").status_code == 422
        assert upload(tenant, self.ROWS, role=Role.VIEWER).status_code == 403
        assert upload(tenant, b"x" * (2 * 1024 * 1024 + 5)).status_code == 413

    def test_template_is_a_valid_import(self, tenant):
        template = tenant.api("GET", "/reconciliation/template").content
        result = upload(tenant, template, preview=True).json()
        assert result["valid_rows"] == result["total_rows"] == 5


def analyze(tenant) -> dict:
    return tenant.api("POST", "/reconciliation/analyze", Role.ACCOUNTANT).json()


def decide(tenant, action: str, *ids: int) -> dict:
    return tenant.api("POST", f"/reconciliation/{action}", json={"record_ids": list(ids)}).json()


class TestMatching:
    def test_exact_match_creates_a_payment_only_after_approval(self, tenant):
        invoice = tenant.invoice(tenant.customer("Acme Ltd"), "500.00")
        tenant.bank("500.00", invoice.invoice_number, "ACME LIMITED")
        record = analyze(tenant)["records"][0]
        assert (record["status"], D(record["confidence"])) == ("Suggested", 100)
        assert "Amount equals the remaining balance" in record["reasons"]
        assert tenant.db.query(Payment).filter_by(invoice_id=invoice.id).count() == 0

        assert decide(tenant, "approve", record["id"])["succeeded"] == [record["id"]]
        state = tenant.api("GET", f"/invoices/{invoice.id}").json()
        assert (state["status"], len(state["payments"])) == ("Paid", 1)
        assert "Matched" not in str(decide(tenant, "approve", record["id"])["succeeded"])
        assert tenant.db.query(Payment).filter_by(invoice_id=invoice.id).count() == 1

    def test_partial_payment(self, tenant):
        invoice = tenant.invoice(tenant.customer("Acme"), "500.00")
        tenant.bank("200.00", invoice.invoice_number, "Acme")
        record = analyze(tenant)["records"][0]
        assert record["match_type"] == "Partial payment"
        decide(tenant, "approve", record["id"])
        assert tenant.api("GET", f"/invoices/{invoice.id}").json()["status"] == "Partially Paid"

    def test_existing_payment_is_linked_not_duplicated(self, tenant):
        invoice = tenant.invoice(tenant.customer("Acme"), "500.00")
        payment = tenant.pay(invoice, "200.00", days_ago=1, reference="WIRE-9")
        tenant.bank("200.00", "WIRE-9", "Acme")
        record = analyze(tenant)["records"][0]
        assert (record["match_type"], record["payment_id"]) == ("Existing payment", payment.id)
        decide(tenant, "approve", record["id"])
        assert D(tenant.api("GET", f"/invoices/{invoice.id}").json()["amount_paid"]) == 200

    def test_payment_recorded_after_analysis_blocks_approval(self, tenant):
        invoice = tenant.invoice(tenant.customer("Acme"), "500.00")
        tenant.bank("200.00", invoice.invoice_number, "Acme")
        record = analyze(tenant)["records"][0]
        tenant.pay(invoice, "200.00")
        result = decide(tenant, "approve", record["id"])
        assert "twice" in result["failed"][0]["message"]
        assert D(tenant.api("GET", f"/invoices/{invoice.id}").json()["amount_paid"]) == 200

    def test_missing_reference_needs_review_and_overpayment_fails(self, tenant):
        invoice = tenant.invoice(tenant.customer("Acme"), "500.00", due=0)
        tenant.bank("500.00", "", "Acme")
        tenant.bank("900.00", invoice.invoice_number, "Acme")
        records = {D(r["bank_transaction"]["amount"]): r for r in analyze(tenant)["records"]}
        assert records[500]["status"] == records[900]["status"] == "Needs Review"
        assert "exceeds" in decide(tenant, "approve", records[900]["id"])["failed"][0]["message"]

    def test_duplicate_bank_rows_and_unmatched(self, tenant):
        tenant.bank("77.00", "X-1", "Someone")
        tenant.bank("77.00", "X-1", "Someone")
        result = analyze(tenant)
        assert (result["duplicates"], result["unmatched"]) == (1, 1)
        assert decide(tenant, "approve", result["records"][0]["id"])["failed"]

    def test_debit_matches_expense(self, tenant):
        expense = tenant.expense("80.00", days_ago=2, vendor="Paper Shop")
        tenant.bank("80.00", party="Paper Shop", kind="Debit", days_ago=1)
        record = analyze(tenant)["records"][0]
        assert record["expense_id"] == expense.id
        decide(tenant, "approve", record["id"])
        assert tenant.api("DELETE", f"/expenses/{expense.id}").status_code == 409

    def test_reject_then_match_manually(self, tenant):
        customer = tenant.customer("Acme")
        first, second = tenant.invoice(customer, "500.00"), tenant.invoice(customer, "800.00")
        bank = tenant.bank("500.00", first.invoice_number, "Acme")
        record = analyze(tenant)["records"][0]
        assert decide(tenant, "reject", record["id"])["succeeded"]
        assert tenant.api("GET", f"/invoices/{first.id}").json()["status"] == "Pending"
        body = {"bank_transaction_id": bank.id, "invoice_id": second.id}
        manual = tenant.api("POST", "/reconciliation/match", Role.ACCOUNTANT, json=body)
        assert manual.status_code == 201
        assert decide(tenant, "approve", manual.json()["id"])["succeeded"]
        assert D(tenant.api("GET", f"/invoices/{second.id}").json()["balance"]) == 300
        assert tenant.api("POST", "/reconciliation/match", json=body).status_code == 409
        statuses = [r["status"] for r in tenant.api("GET", "/reconciliation/history").json()["items"]]
        assert statuses == ["Matched", "Rejected"]
        assert tenant.api("GET", "/reconciliation/summary").json()["Matched"] == 1

    def test_manual_match_rules(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "50.00")
        too_big, debit = tenant.bank("51.00"), tenant.bank("10.00", kind="Debit")
        for tx in (too_big, debit):
            body = {"bank_transaction_id": tx.id, "invoice_id": invoice.id}
            assert tenant.api("POST", "/reconciliation/match", json=body).status_code == 422

    def test_records_of_other_organizations(self, tenant, other):
        invoice = other.invoice(other.customer("Acme"), "500.00")
        other.bank("500.00", invoice.invoice_number, "Acme")
        record = analyze(other)["records"][0]
        assert decide(tenant, "approve", record["id"])["succeeded"] == []
        assert tenant.api("GET", "/reconciliation/history").json()["total"] == 0


def test_bank_rows_use_past_dates(tenant):
    row = tenant.bank("1.00", days_ago=3)
    assert tenant.db.get(BankTransaction, row.id).transaction_date == today() - timedelta(days=3)


@pytest.mark.parametrize(
    ("dates", "order", "expected"),
    [
        (["2026/1/5"], "auto", [date(2026, 1, 5)]),
        (["05-Jan-2026", "5 Jan 2026"], "auto", [date(2026, 1, 5)] * 2),
        (["13-01-2026", "05-01-2026"], "auto", [date(2026, 1, 13), date(2026, 1, 5)]),
        (["1/13/2026", "1/5/2026"], "auto", [date(2026, 1, 13), date(2026, 1, 5)]),
        (["05-01-2026"], "dmy", [date(2026, 1, 5)]),
        (["1/5/2026"], "mdy", [date(2026, 1, 5)]),
        (["05.05.2026"], "auto", [date(2026, 5, 5)]),
    ],
)
def test_csv_date_formats(dates, order, expected):
    lines = [f"T{n},{value},,1,Credit,," for n, value in enumerate(dates)]
    rows, errors, _ = parse_bank_csv(csv(*lines), 10_000, date_order=order)
    assert not errors
    assert [row["transaction_date"] for row in rows] == expected


@pytest.mark.parametrize("value", ["05-01-2026", "31-02-2026", "05-01-26", "soon"])
def test_csv_never_guesses_a_date(value):
    rows, errors, _ = parse_bank_csv(csv(f"T1,{value},,1,Credit,,"), 10_000)
    assert not rows
    assert "YYYY-MM-DD" in errors[0]["message"]


def test_csv_blank_rows_are_ignored():
    rows, errors, total = parse_bank_csv(csv(",,,,,,", "T1,2026-01-02,,1,Bank Transfer,,", ",,,,,,"), 10_000)
    assert (rows, total) == ([], 1)
    assert errors == [
        {"row": 3, "message": "Transaction Type 'Bank Transfer' must be Credit (money in) or Debit (money out)."}
    ]
