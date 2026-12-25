"""Regression tests: one for each defect that was fixed."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from backend.app.agents.tools import build_tools
from backend.app.core.permissions import Role
from backend.app.models import BankTransaction, Payment, ReconciliationRecord
from backend.app.services.payment_service import PaymentService
from backend.app.services.reconciliation_service import ReconciliationService
from backend.app.utils.dates import today


def matched(tenant, amount="400.00"):
    """An invoice paid through an approved bank match. Returns ``(invoice, transaction, record)``."""
    invoice = tenant.invoice(tenant.customer("Acme Tools"), "1000.00")
    tx = tenant.bank(amount, invoice.invoice_number, "Acme Tools")
    service = ReconciliationService(tenant.ctx())
    [proposal] = service.analyze()["records"]
    service.approve(proposal.id)
    return invoice, tx, tenant.db.get(ReconciliationRecord, proposal.id)


class TestVoidedReconciledPayment:
    """AUD-01: voiding left the bank transaction "Matched" to money that no longer counted."""

    def test_void_reopens_the_bank_transaction(self, tenant):
        invoice, tx, record = matched(tenant)
        PaymentService(tenant.ctx()).void(record.payment_id, "Wrong customer")
        tenant.db.expire_all()
        assert tenant.db.get(BankTransaction, tx.id).status == "Unmatched"
        assert tenant.db.get(ReconciliationRecord, record.id).status == "Rejected"
        assert invoice.amount_paid == 0

    def test_the_same_transaction_can_be_matched_again(self, tenant):
        invoice, tx, record = matched(tenant)
        first = record.payment_id
        PaymentService(tenant.ctx()).void(first, "Entered twice")
        service = ReconciliationService(tenant.ctx())
        [proposal] = service.analyze()["records"]
        service.approve(proposal.id)
        tenant.db.expire_all()
        again = tenant.db.get(ReconciliationRecord, proposal.id).payment
        assert again.id != first
        assert again.status == "Completed"
        assert tenant.db.get(BankTransaction, tx.id).status == "Matched"
        assert invoice.amount_paid == Decimal("400.00")

    def test_a_retry_never_returns_a_voided_payment(self, tenant):
        invoice = tenant.invoice(tenant.customer())
        payment = tenant.pay(invoice, "100.00", idempotency_key="same-key")
        PaymentService(tenant.ctx()).void(payment.id, "Mistake")
        body = {
            "invoice_id": invoice.id,
            "payment_date": today().isoformat(),
            "amount": "100.00",
            "payment_method": "Cash",
        }
        response = tenant.api("POST", "/payments", json=body, headers={"Idempotency-Key": "same-key"})
        assert response.status_code == 409
        assert "voided" in response.json()["message"]


def test_aging_keeps_customers_with_the_same_name_apart(tenant):
    """AUD-02: two customers called the same were added together."""
    for amount in ("100.00", "250.00"):
        tenant.invoice(tenant.customer("Twin Traders"), amount)
    rows = tenant.api("GET", "/reports/aging").json()["rows"]
    assert sorted(r["total"] for r in rows) == [100.0, 250.0]


class TestExpenseBehindABankMatch:
    """AUD-03: a reconciled expense could be edited away from the bank amount."""

    def _match(self, tenant, approve):
        expense = tenant.expense("80.00", vendor="City Power")
        tenant.bank("80.00", party="City Power", kind="Debit")
        service = ReconciliationService(tenant.ctx())
        [proposal] = service.analyze()["records"]
        if approve:
            service.approve(proposal.id)
        return expense, proposal

    def _edit(self, tenant, expense, **changes):
        body = {
            "expense_date": expense.expense_date.isoformat(),
            "category": expense.category,
            "vendor": expense.vendor,
            "amount": "80.00",
            "payment_method": "Bank Transfer",
        }
        return tenant.api("PUT", f"/expenses/{expense.id}", json=body | changes)

    def test_amount_is_locked_but_details_are_not(self, tenant):
        expense, _ = self._match(tenant, approve=True)
        assert self._edit(tenant, expense, amount="95.00").status_code == 409
        assert self._edit(tenant, expense, description="December bill").status_code == 200

    def test_a_proposal_is_checked_again_on_approval(self, tenant):
        expense, proposal = self._match(tenant, approve=False)
        assert self._edit(tenant, expense, amount="95.00").status_code == 200
        result = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [proposal.id]}).json()
        assert result["succeeded"] == []
        assert "amount" in result["failed"][0]["message"]


class TestReopenedTransactions:
    """AUD-04: rejected debits and wrongly flagged duplicates could never be handled again."""

    def test_rejected_debit_can_be_analysed_again(self, tenant):
        tenant.expense("80.00", vendor="City Power")
        tx = tenant.bank("80.00", party="City Power", kind="Debit")
        service = ReconciliationService(tenant.ctx())
        service.reject(service.analyze()["records"][0].id)
        response = tenant.api("POST", f"/reconciliation/transactions/{tx.id}/reopen", Role.ACCOUNTANT)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "Unmatched"
        assert service.analyze()["suggested"] == 1

    def test_a_rejected_duplicate_flag_is_not_raised_again(self, tenant):
        invoices = [tenant.invoice(tenant.customer("Acme Tools"), "400.00") for _ in range(2)]
        del invoices
        tenant.bank("400.00", "WIRE-1", "Acme Tools")
        second = tenant.bank("400.00", "WIRE-1", "Acme Tools")
        service = ReconciliationService(tenant.ctx())
        flagged = [r for r in service.analyze()["records"] if r.status == "Duplicate"]
        assert [r.bank_transaction.id for r in flagged] == [second.id]
        service.reject(flagged[0].id)
        service.reopen(second.id)
        assert service.analyze()["duplicates"] == 0

    def test_matched_transactions_cannot_be_reopened(self, tenant, other):
        _, tx, _ = matched(tenant)
        path = f"/reconciliation/transactions/{tx.id}/reopen"
        assert tenant.api("POST", path).status_code == 409
        assert tenant.api("POST", path, Role.VIEWER).status_code == 403
        assert other.api("POST", path).status_code == 404


class TestExtremeDates:
    """AUD-05: a mistyped year was accepted and then broke the cash forecast for everyone."""

    @pytest.mark.parametrize(("issued", "due"), [("2026-01-01", "9999-12-31"), ("0026-01-01", "0026-02-01")])
    def test_implausible_invoice_dates_are_refused(self, tenant, issued, due):
        body = {
            "customer_id": tenant.customer().id,
            "issue_date": issued,
            "due_date": due,
            "items": [{"description": "Work", "quantity": "1", "unit_price": "10"}],
        }
        response = tenant.api("POST", "/invoices", json=body)
        assert response.status_code == 422
        assert "2000" in response.json()["message"]

    def test_forecast_survives_a_far_away_due_date(self, tenant):
        customer = tenant.customer()
        tenant.pay(tenant.invoice(customer, issued=60, due=30), "1000.00")  # gives an average delay
        invoice = tenant.invoice(customer)
        invoice.due_date = date(9999, 12, 31)  # stored by an earlier version
        tenant.db.commit()
        assert tenant.api("POST", "/ai/forecast", json={"horizon_days": 30}).status_code == 200

    def test_implausible_report_range(self, tenant):
        params = {"start_date": "0001-01-01", "end_date": "0001-01-05"}
        assert tenant.api("GET", "/dashboard/summary", params=params).status_code == 422

    def test_implausible_bank_date(self, tenant):
        text = (
            "Transaction ID,Transaction Date,Description,Amount,Transaction Type,Reference Number,Customer Name\n"
            "T1,0202-01-05,x,10,Credit,,\n"
        )
        files = {"file": ("bank.csv", text.encode(), "text/csv")}
        result = tenant.api("POST", "/reconciliation/import", files=files, params={"preview": True}).json()
        assert "2000" in result["errors"][0]["message"]


def test_half_a_date_range_is_an_error(tenant):
    """AUD-06: with one date missing the filter was silently ignored."""
    response = tenant.api("GET", "/dashboard/summary", params={"start_date": "2026-01-01"})
    assert response.status_code == 422


def test_payment_cannot_be_dated_before_the_invoice(tenant):
    """AUD-07: accepted, although the anomaly rules then reported it as inconsistent."""
    invoice = tenant.invoice(tenant.customer(), issued=5)
    body = {"invoice_id": invoice.id, "amount": "10.00", "payment_method": "Cash"}
    early = body | {"payment_date": (invoice.issue_date - timedelta(days=1)).isoformat()}
    assert tenant.api("POST", "/payments", json=early).status_code == 422
    same_day = body | {"payment_date": invoice.issue_date.isoformat()}
    assert tenant.api("POST", "/payments", json=same_day).status_code == 201


def test_unexpected_tool_failure_becomes_a_message(tenant, monkeypatch):
    """AUD-08: any error other than a business error ended the chat with status 500."""

    def broken(*_args, **_kwargs):
        raise RuntimeError("secret internals")

    monkeypatch.setattr("backend.app.agents.tools.FinancialTools.get_total_outstanding", broken)
    response = tenant.api("POST", "/ai/chat", json={"message": "What is my total outstanding balance?"})
    assert response.status_code == 200
    assert "secret internals" not in response.text
    assert "could not" in response.json()["answer"]


def test_partially_paid_filter_agrees_with_the_assistant(tenant):
    """AUD-09: the assistant counted late partial payments, its own status filter did not."""
    customer = tenant.customer()
    for due in (-20, 15):
        tenant.pay(tenant.invoice(customer, due=due, issued=20), "100.00")
    tools = build_tools(tenant.ctx())
    assert tools["get_all_invoices"].invoke({"status": "Partially Paid"})["count"] == 2


class TestAssistantWording:
    """AUD-10: ordinary questions that were refused or misunderstood."""

    @pytest.mark.parametrize(
        ("question", "intent"),
        [
            ("Which customers consistently pay late?", "payment_behaviour"),
            ("Which invoices should I prioritize collecting?", "collection_priority"),
            ("What happens if expenses increase by 20%?", "scenario"),
            ("Create payment reminders for overdue customers", "reminders"),
            ("What is my totl outstandng balnce?", "outstanding_total"),
            ("Which invoces are overdeu?", "overdue_invoices"),
            ("Show customers with outstanding above $2,000 for the previous quarter", "top_debtors"),
            ("What are my highest expenses?", "expenses"),
        ],
    )
    def test_question_is_understood(self, tenant, question, intent):
        answer = tenant.api("POST", "/ai/chat", json={"message": question}).json()
        assert intent in answer["intents"]

    def test_changes_are_still_refused(self, tenant):
        for text in ("Delete invoice INV-2026-0001", "Create an invoice for Acme", "Record a payment of $5"):
            assert tenant.api("POST", "/ai/chat", json={"message": text}).json()["intents"] == ["write_request"]


def test_payments_are_not_lost_by_the_void_fix(tenant):
    """Voiding an ordinary payment still leaves unrelated bank records alone."""
    _, tx, _ = matched(tenant)
    payment = tenant.pay(tenant.invoice(tenant.customer()), "50.00")
    PaymentService(tenant.ctx()).void(payment.id, "Mistake")
    tenant.db.expire_all()
    assert tenant.db.get(BankTransaction, tx.id).status == "Matched"
    assert tenant.db.query(Payment).filter_by(organization_id=tenant.org.id, status="Completed").count() == 1


class TestEverydayQuestions:
    """AUD-14: common questions were refused, or answered for a period with no records."""

    def ask(self, tenant, question):
        return tenant.api("POST", "/ai/chat", json={"message": question}).json()["answer"]

    def test_invoices_by_status(self, tenant):
        customer = tenant.customer()
        tenant.pay(tenant.invoice(customer, "125.00"), "125.00")
        tenant.invoice(customer, "80.00", is_draft=True)
        partly = tenant.invoice(customer, "50.00")
        tenant.pay(partly, "20.00")
        assert "1 paid invoices** with a total of $125.00" in self.ask(tenant, "Show paid invoices")
        assert "1 paid invoices" in self.ask(tenant, "Which invoices have been paid?")
        assert "1 draft invoices** with a total of $80.00" in self.ask(tenant, "Which invoices are drafts?")
        assert "0 cancelled invoices" in self.ask(tenant, "List cancelled invoices")
        assert "1 matching invoices" in self.ask(tenant, "Show partially paid invoices")

    def test_what_falls_due(self, tenant):
        customer = tenant.customer()
        tenant.invoice(customer, "10.00", due=0)
        tenant.invoice(customer, "20.00", due=-5)
        tenant.invoice(customer, "40.00", due=-20)
        tenant.invoice(customer, "80.00", due=3)  # already late, so not upcoming
        assert "2 invoices** worth $30.00" in self.ask(tenant, "What is due next week?")
        assert "1 invoices** worth $10.00" in self.ask(tenant, "Which invoices are due today?")
        assert "3 invoices** worth $70.00" in self.ask(tenant, "Which invoices are due in 30 days?")
        assert "2 invoices** worth $30.00" in self.ask(tenant, "Show upcoming invoices")

    def test_questions_without_a_period_look_back_a_year(self, tenant):
        tenant.expense("90.00", days_ago=70)
        assert "$90.00" in self.ask(tenant, "What were my biggest expenses?")
        assert "$0.00" in self.ask(tenant, "What were my expenses this month?")
