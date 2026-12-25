"""Repeat-safe creation, the second-approver rule, payment instructions and the books and bank check."""

import io
import uuid
from datetime import timedelta
from decimal import Decimal as D

import httpx
import pytest
from pypdf import PdfReader
from sqlalchemy import func, select

from backend.app.core.permissions import Role
from backend.app.core.security import hash_password
from backend.app.models import AuditLog, Expense, Invoice, Notification, PendingApproval, ReconciliationRecord, User
from backend.app.utils.dates import today
from frontend.services import api_client

from ..conftest import PASSWORD


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


def invoice_body(customer, amount: str = "100.00") -> dict:
    return {
        "customer_id": customer.id,
        "issue_date": today().isoformat(),
        "due_date": (today() + timedelta(days=30)).isoformat(),
        "items": [{"description": "Work", "quantity": "1", "unit_price": amount}],
    }


def expense_body(amount: str = "40.00", **extra) -> dict:
    return {"expense_date": today().isoformat(), "category": "Rent", "vendor": "Landlord", "amount": amount, **extra}


def count(tenant, model) -> int:
    tenant.db.rollback()  # see what other sessions committed
    return tenant.db.scalar(select(func.count()).where(model.organization_id == tenant.org.id))


def second_admin(tenant) -> dict[str, str]:
    """Headers of another administrator of the same organization."""
    email = f"second-{uuid.uuid4().hex[:8]}@example.com"
    tenant.db.add(
        User(
            organization_id=tenant.org.id,
            email=email,
            full_name="Second Admin",
            hashed_password=hash_password(PASSWORD, 4),
            role=Role.ADMIN.value,
        )
    )
    tenant.db.commit()
    token = tenant.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).json()
    return {"Authorization": f"Bearer {token['access_token']}"}


class TestRepeatSafeCreation:
    @pytest.mark.parametrize(("path", "model"), [("/invoices", Invoice), ("/expenses", Expense)])
    def test_a_repeated_request_returns_the_first_record(self, tenant, path, model):
        body = invoice_body(tenant.customer()) if model is Invoice else expense_body()
        headers = key()
        first = tenant.api("POST", path, json=body, headers=headers)
        again = tenant.api("POST", path, json=body, headers=headers)
        assert first.status_code == again.status_code == 201, again.text
        assert first.json()["id"] == again.json()["id"]
        assert count(tenant, model) == 1

    def test_a_repeat_uses_no_invoice_number(self, tenant):
        customer, headers = tenant.customer(), key()
        first = tenant.api("POST", "/invoices", json=invoice_body(customer), headers=headers).json()
        tenant.api("POST", "/invoices", json=invoice_body(customer), headers=headers)
        following = tenant.api("POST", "/invoices", json=invoice_body(customer), headers=key()).json()
        numbers = [int(invoice["invoice_number"].rsplit("-", 1)[1]) for invoice in (first, following)]
        assert numbers[1] == numbers[0] + 1

    @pytest.mark.parametrize("path", ["/invoices", "/expenses"])
    def test_one_key_cannot_stand_for_two_records(self, tenant, path):
        customer, headers = tenant.customer(), key()
        first, second = (
            [invoice_body(customer, amount) for amount in ("10.00", "11.00")]
            if path == "/invoices"
            else [expense_body(amount) for amount in ("10.00", "11.00")]
        )
        assert tenant.api("POST", path, json=first, headers=headers).status_code == 201
        changed = tenant.api("POST", path, json=second, headers=headers)
        assert changed.status_code == 409
        assert "already saved" in changed.json()["message"]

    def test_requests_without_a_key_are_separate(self, tenant):
        for _ in range(2):
            assert tenant.api("POST", "/expenses", json=expense_body()).status_code == 201
        assert count(tenant, Expense) == 2

    def test_keys_belong_to_one_organization(self, tenant, other):
        headers = key()
        mine = tenant.api("POST", "/expenses", json=expense_body(), headers=headers).json()
        theirs = other.api("POST", "/expenses", json=expense_body(), headers=headers)
        assert theirs.status_code == 201
        assert theirs.json()["id"] != mine["id"]

    def test_a_request_that_failed_can_be_corrected_under_the_same_key(self, tenant):
        headers = key()
        future = expense_body(expense_date=(today() + timedelta(days=2)).isoformat())
        assert tenant.api("POST", "/expenses", json=future, headers=headers).status_code == 422
        assert tenant.api("POST", "/expenses", json=expense_body(), headers=headers).status_code == 201

    def test_short_keys_are_refused(self, tenant):
        response = tenant.api("POST", "/expenses", json=expense_body(), headers={"Idempotency-Key": "abc"})
        assert response.status_code == 422


def propose(tenant, role: Role = Role.ADMIN) -> int:
    """An invoice, its bank line and one proposed match made by ``role``."""
    invoice = tenant.invoice(tenant.customer(), "250.00")
    tenant.bank("250.00", reference=invoice.invoice_number)
    assert tenant.api("POST", "/reconciliation/analyze", role).status_code == 200
    tenant.db.rollback()
    return tenant.db.scalar(
        select(func.max(ReconciliationRecord.id)).where(ReconciliationRecord.organization_id == tenant.org.id)
    )


def require_second(tenant) -> None:
    tenant.settings.require_second_approver = True
    tenant.db.commit()


class TestSecondApprover:
    def test_off_by_default(self, tenant):
        record = propose(tenant)
        result = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [record]}).json()
        assert result["succeeded"] == [record]

    def test_the_proposer_cannot_approve_but_someone_else_can(self, tenant):
        require_second(tenant)
        record = propose(tenant)
        mine = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [record]}).json()
        assert mine["succeeded"] == []
        assert "another administrator" in mine["failed"][0]["message"]
        headers = second_admin(tenant)
        theirs = tenant.client.post("/api/v1/reconciliation/approve", json={"record_ids": [record]}, headers=headers)
        assert theirs.json()["succeeded"] == [record]

    def test_an_accountant_can_do_the_proposing(self, tenant):
        require_second(tenant)
        record = propose(tenant, Role.ACCOUNTANT)
        result = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [record]}).json()
        assert result["succeeded"] == [record]

    def test_a_match_chosen_by_hand_counts_as_proposed(self, tenant):
        require_second(tenant)
        invoice = tenant.invoice(tenant.customer(), "90.00")
        line = tenant.bank("90.00")
        body = {"bank_transaction_id": line.id, "invoice_id": invoice.id}
        record = tenant.api("POST", "/reconciliation/match", json=body).json()["id"]
        result = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [record]}).json()
        assert result["succeeded"] == []

    def request_from_assistant(self, tenant) -> dict:
        invoice = tenant.invoice(tenant.customer(), "320.00")
        tenant.bank("320.00", reference=invoice.invoice_number)
        assert tenant.api("POST", "/ai/chat", json={"message": "Reconcile my bank transactions."}).status_code == 200
        return tenant.api("GET", "/ai/approvals").json()[0]

    def test_a_blocked_request_stays_open_for_someone_else(self, tenant):
        require_second(tenant)
        item = self.request_from_assistant(tenant)
        assert "another administrator" in item["blocked"]
        path = f"/ai/approvals/{item['id']}/decision"
        assert tenant.api("POST", path, json={"approve": True}).status_code == 403
        tenant.db.rollback()
        assert tenant.db.get(PendingApproval, item["id"]).status == "Pending"
        headers = second_admin(tenant)
        seen = tenant.client.get("/api/v1/ai/approvals", headers=headers).json()[0]
        assert seen["blocked"] is None
        done = tenant.client.post(f"/api/v1{path}", json={"approve": True}, headers=headers)
        assert done.status_code == 200, done.text
        assert len(done.json()["succeeded"]) == 1

    def test_the_reason_for_declining_is_kept(self, tenant):
        require_second(tenant)
        item = self.request_from_assistant(tenant)
        body = {"approve": False, "reason": "Wrong customer"}
        assert tenant.api("POST", f"/ai/approvals/{item['id']}/decision", json=body).status_code == 200
        seen = tenant.api("GET", "/ai/approvals?include_decided=true").json()[0]
        assert (seen["status"], seen["reason"], seen["blocked"]) == ("Rejected", "Wrong customer", None)
        tenant.db.rollback()
        entry = tenant.db.scalar(
            select(AuditLog).where(AuditLog.organization_id == tenant.org.id, AuditLog.action == "approval.rejected")
        )
        assert entry.details["reason"] == "Wrong customer"


def save_settings(tenant, role: Role = Role.ADMIN, **changes):
    current = tenant.api("GET", "/settings").json()
    keep = ("currency_code", "address", "default_tax_rate", "default_payment_terms_days", "fiscal_year_start_month")
    body = {name: current[name] for name in (*keep, "opening_cash_balance", "low_cash_threshold")}
    return tenant.api("PUT", "/settings", role, json=body | changes)


def pdf_text(tenant, invoice) -> str:
    content = tenant.api("GET", f"/invoices/{invoice.id}/pdf").content
    return " ".join(" ".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages).split())


class TestPaymentInstructions:
    def test_lines_are_kept_and_the_change_is_reported(self, tenant):
        text = "Example Bank\n\n  Account 1234  \x00\nQuote the invoice number"
        saved = save_settings(tenant, payment_instructions=text).json()
        assert saved["payment_instructions"] == "Example Bank\nAccount 1234\nQuote the invoice number"
        tenant.db.rollback()
        mine = tenant.org.id
        entry = tenant.db.scalar(
            select(AuditLog).where(
                AuditLog.organization_id == mine, AuditLog.action == "settings.payment_instructions_changed"
            )
        )
        assert entry.details["new"] == saved["payment_instructions"]
        assert tenant.db.scalar(
            select(Notification.id).where(Notification.organization_id == mine, Notification.category == "security")
        )

    def test_saving_without_the_field_keeps_it_and_reports_nothing(self, tenant):
        save_settings(tenant, payment_instructions="Example Bank", require_second_approver=True)
        kept = save_settings(tenant).json()
        assert (kept["payment_instructions"], kept["require_second_approver"]) == ("Example Bank", True)
        tenant.db.rollback()
        changes = tenant.db.scalar(
            select(func.count()).where(
                AuditLog.organization_id == tenant.org.id, AuditLog.action == "settings.payment_instructions_changed"
            )
        )
        assert changes == 1

    def test_only_an_administrator_may_change_it(self, tenant):
        assert save_settings(tenant, Role.ACCOUNTANT, payment_instructions="Mine now").status_code == 403

    def test_unpaid_invoices_show_it_with_a_warning(self, tenant):
        save_settings(tenant, payment_instructions="Example Bank\nAccount 1234")
        invoice = tenant.invoice(tenant.customer(), "75.00")
        shown = pdf_text(tenant, invoice)
        assert "Account 1234" in shown
        assert "We never change these details by e-mail" in shown
        tenant.pay(invoice, "75.00")
        assert "Account 1234" not in pdf_text(tenant, invoice)


class TestBooksAndBank:
    def test_nothing_to_compare_without_a_statement(self, tenant):
        result = tenant.api("GET", "/reconciliation/tie-out").json()
        assert (result["start_date"], result["currencies"]) == (None, [])

    def test_unexplained_money_on_both_sides(self, tenant):
        customer = tenant.customer()
        matched = tenant.invoice(customer, "100.00", issued=20)
        tenant.bank("100.00", days_ago=10, reference=matched.invoice_number)
        tenant.bank("40.00", days_ago=5)  # money nobody recorded
        tenant.bank("15.00", days_ago=1, kind="Debit")
        tenant.pay(tenant.invoice(customer, "60.00", issued=20), "60.00", days_ago=3)  # not at the bank
        tenant.pay(tenant.invoice(customer, "7.00", issued=20), "7.00", days_ago=2, method="Cash")
        tenant.pay(tenant.invoice(customer, "9.00", issued=40), "9.00", days_ago=30)  # before the statement
        tenant.api("POST", "/expenses", json=expense_body("25.00", expense_date=(today() - timedelta(4)).isoformat()))
        record = tenant.api("POST", "/reconciliation/analyze").json()["records"][0]["id"]
        tenant.api("POST", "/reconciliation/approve", json={"record_ids": [record]})

        result = tenant.api("GET", "/reconciliation/tie-out").json()
        assert result["start_date"] == (today() - timedelta(10)).isoformat()
        assert [D(row["amount"]) for row in result["bank_only"]] == [D("40.00"), D("-15.00")]
        assert [D(row["amount"]) for row in result["books_only"]] == [D("-25.00"), D("60.00")]
        (usd,) = result["currencies"]
        assert (usd["bank_count"], usd["books_count"]) == (2, 2)
        # The bank shows 25 more coming in; the books show 35 more: the bank is 10 short.
        assert D(usd["difference"]) == D("-10.00")

    def test_currencies_are_never_added_together(self, tenant):
        tenant.bank("10.00")
        tenant.bank("20.00").currency = "EUR"
        tenant.db.commit()
        result = tenant.api("GET", "/reconciliation/tie-out").json()
        assert {c["currency"]: D(c["difference"]) for c in result["currencies"]} == {"EUR": D(20), "USD": D(10)}

    def test_a_chosen_range_and_a_reversed_one(self, tenant):
        tenant.bank("10.00", days_ago=40)
        tenant.bank("11.00", days_ago=2)
        since = (today() - timedelta(7)).isoformat()
        result = tenant.api("GET", f"/reconciliation/tie-out?start_date={since}").json()
        assert [D(row["amount"]) for row in result["bank_only"]] == [D("11.00")]
        backwards = f"/reconciliation/tie-out?start_date={today().isoformat()}&end_date={since}"
        assert tenant.api("GET", backwards).status_code == 422

    def test_each_organization_sees_its_own(self, tenant, other):
        tenant.bank("10.00")
        assert other.api("GET", "/reconciliation/tie-out").json()["bank_only"] == []

    @pytest.mark.parametrize("fmt", ["csv", "xlsx", "pdf"])
    def test_download(self, tenant, fmt):
        tenant.bank("10.00", description="=HYPERLINK(1)")
        response = tenant.api("GET", f"/reconciliation/tie-out/export?format={fmt}")
        assert response.status_code == 200, response.text
        assert len(response.content) > 100
        if fmt == "csv":
            assert "'=HYPERLINK(1)" in response.text  # not run as a formula by a spreadsheet


class FlakyServer:
    """Fails the first ``failures`` requests, then answers."""

    def __init__(self, failures: int) -> None:
        self.failures, self.calls = failures, []

    def request(self, method, path, **options):
        self.calls.append((method, options.get("timeout")))
        if len(self.calls) <= self.failures:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={})


class TestReadingRetries:
    def serve(self, monkeypatch, failures: int) -> FlakyServer:
        server = FlakyServer(failures)
        monkeypatch.setattr(api_client, "_http", lambda: server)
        return server

    def test_a_read_is_tried_once_more_with_a_short_limit(self, monkeypatch):
        server = self.serve(monkeypatch, failures=1)
        assert api_client.send(None, "GET", "/x").status_code == 200
        assert [timeout for _, timeout in server.calls] == [api_client.READ_TIMEOUT] * 2

    def test_a_read_gives_up_after_the_second_try(self, monkeypatch):
        server = self.serve(monkeypatch, failures=2)
        with pytest.raises(api_client.ApiError, match="too long"):
            api_client.send(None, "GET", "/x")
        assert len(server.calls) == 2

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
    def test_saving_is_never_repeated(self, monkeypatch, method):
        server = self.serve(monkeypatch, failures=1)
        with pytest.raises(api_client.ApiError):
            api_client.send(None, method, "/x")
        assert len(server.calls) == 1
