"""Customers, invoices, payments and expenses through the REST API."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal as D

import pytest

from backend.app.core.config import get_settings
from backend.app.core.errors import AppError
from backend.app.core.permissions import Role
from backend.app.database.session import new_session
from backend.app.models import Expense, Invoice, Payment, User
from backend.app.schemas.finance import ExpenseIn, InvoiceIn, PaymentIn
from backend.app.services.context import RequestContext
from backend.app.services.expense_service import ExpenseService
from backend.app.services.invoice_service import InvoiceService
from backend.app.services.payment_service import PaymentService
from backend.app.utils.dates import today


def invoice_body(customer_id: int, **changes) -> dict:
    return {
        "customer_id": customer_id,
        "issue_date": today().isoformat(),
        "due_date": (today() + timedelta(days=30)).isoformat(),
        "items": [
            {"description": "Work", "quantity": "2", "unit_price": "250.00"},
            {"description": "Travel", "quantity": "1", "unit_price": "100.00"},
        ],
        "discount": "100.00",
        "tax_rate": "10",
    } | changes


def payment_body(invoice_id: int, amount: str, reference: str = "") -> dict:
    return {
        "invoice_id": invoice_id,
        "payment_date": today().isoformat(),
        "amount": amount,
        "payment_method": "Bank Transfer",
        "transaction_reference": reference,
    }


class TestCustomers:
    BODY = {
        "customer_name": "Ann Lee",
        "company_name": "Orchid Labs",
        "email": "ann@orchid-labs.com",
        "city": "Oslo",
        "country": "Norway",
        "credit_limit": "5000.00",
    }

    def test_crud(self, tenant):
        created = tenant.api("POST", "/customers", json=self.BODY)
        assert created.status_code == 201
        path = f"/customers/{created.json()['id']}"
        assert tenant.api("PUT", path, json=self.BODY | {"city": "Bergen"}).json()["city"] == "Bergen"
        assert tenant.api("POST", f"{path}/deactivate").json()["status"] == "Inactive"
        assert tenant.api("POST", f"{path}/activate").json()["status"] == "Active"
        assert tenant.api("DELETE", path).status_code == 204
        assert tenant.api("GET", path).status_code == 404

    def test_validation_and_duplicates(self, tenant):
        assert tenant.api("POST", "/customers", json=self.BODY | {"email": "nope"}).status_code == 422
        assert tenant.api("POST", "/customers", json=self.BODY | {"credit_limit": "-1"}).status_code == 422
        assert tenant.api("POST", "/customers", json=self.BODY).status_code == 201
        assert tenant.api("POST", "/customers", json=self.BODY).status_code == 409

    def test_search_filter_sort_and_paging(self, tenant):
        for name in ("Alpha 100% Ltd", "Beta Ltd", "Gamma Ltd"):
            tenant.customer(name, country="Spain" if name.startswith("B") else "Peru")
        names = lambda **p: [c["company_name"] for c in tenant.api("GET", "/customers", params=p).json()["items"]]  # noqa: E731
        assert names(search="100%") == ["Alpha 100% Ltd"]  # wildcard characters are literal
        assert names(country="Spain") == ["Beta Ltd"]
        assert names(page_size=1, page=2) == ["Beta Ltd"]
        assert names(sort_by="company_name", descending=True)[0] == "Gamma Ltd"
        assert tenant.api("GET", "/customers", params={"sort_by": "password"}).status_code == 422

    def test_customer_with_records_cannot_be_deleted(self, tenant):
        customer = tenant.customer()
        invoice = tenant.invoice(customer, "500.00", due=5)
        tenant.pay(invoice, "200.00")
        assert tenant.api("DELETE", f"/customers/{customer.id}").status_code == 409
        detail = tenant.api("GET", f"/customers/{customer.id}").json()
        assert D(detail["outstanding_balance"]) == D(detail["overdue_balance"]) == 300
        assert (D(detail["total_invoiced"]), D(detail["total_paid"])) == (500, 200)
        assert len(detail["invoices"]) == len(detail["payments"]) == 1


class TestInvoices:
    def test_create_computes_totals_on_the_server(self, tenant):
        response = tenant.api("POST", "/invoices", json=invoice_body(tenant.customer().id))
        assert response.status_code == 201
        data = response.json()
        assert (D(data["subtotal"]), D(data["tax_amount"]), D(data["total_amount"])) == (600, 50, 550)
        assert (data["status"], D(data["balance"]), len(data["items"])) == ("Pending", 550, 2)

    def test_numbers_are_sequential_per_year_and_organization(self, tenant, other):
        year = today().year
        numbers = [
            tenant.api("POST", "/invoices", json=invoice_body(c.id)).json()["invoice_number"]
            for c in [tenant.customer()] * 2
        ]
        assert numbers == [f"INV-{year}-0001", f"INV-{year}-0002"]
        assert (
            other.api("POST", "/invoices", json=invoice_body(other.customer().id)).json()["invoice_number"]
            == numbers[0]
        )

    @pytest.mark.parametrize(
        "changes",
        [
            {"due_date": "2000-01-01"},
            {"items": []},
            {"items": [{"description": "x", "quantity": "0", "unit_price": "1"}]},
            {"items": [{"description": "x", "quantity": "1", "unit_price": "-1"}]},
            {"items": [{"description": "x", "quantity": "1", "unit_price": "1.999"}]},
            {"discount": "9999"},
            {"tax_rate": "101"},
        ],
    )
    def test_invalid_invoices(self, tenant, changes):
        assert tenant.api("POST", "/invoices", json=invoice_body(tenant.customer().id, **changes)).status_code == 422

    def test_inactive_customer(self, tenant):
        customer = tenant.customer(status="Inactive")
        assert tenant.api("POST", "/invoices", json=invoice_body(customer.id)).status_code == 422

    def test_draft_lifecycle(self, tenant):
        customer = tenant.customer()
        draft = tenant.api("POST", "/invoices", json=invoice_body(customer.id, is_draft=True)).json()
        path = f"/invoices/{draft['id']}"
        assert (draft["status"], D(draft["balance"])) == ("Draft", 0)
        assert tenant.api("POST", "/payments", json=payment_body(draft["id"], "1")).status_code == 409
        edited = tenant.api("PUT", path, json=invoice_body(customer.id, is_draft=True, discount="0")).json()
        assert (D(edited["total_amount"]), len(edited["items"])) == (660, 2)
        assert tenant.api("POST", f"{path}/issue").json()["status"] == "Pending"
        assert tenant.api("POST", f"{path}/issue").status_code == 409
        assert tenant.api("DELETE", path).status_code == 409
        assert tenant.api("PUT", path, json=invoice_body(customer.id, is_draft=True)).status_code == 409
        assert tenant.api("POST", f"{path}/cancel").json()["status"] == "Cancelled"
        second = tenant.api("POST", "/invoices", json=invoice_body(customer.id, is_draft=True)).json()
        assert tenant.api("DELETE", f"/invoices/{second['id']}").status_code == 204

    def test_paid_invoice_is_protected(self, tenant):
        customer = tenant.customer()
        invoice = tenant.invoice(customer, "100.00")
        tenant.pay(invoice, "100.00")
        path = f"/invoices/{invoice.id}"
        assert tenant.api("DELETE", path).status_code == 409
        assert tenant.api("POST", f"{path}/cancel").status_code == 409
        assert tenant.api("PUT", path, json=invoice_body(customer.id)).status_code == 409

    def test_overdue_is_dynamic_and_filterable(self, tenant):
        customer = tenant.customer()
        late, fresh = tenant.invoice(customer, due=1), tenant.invoice(customer, due=0)
        partial = tenant.invoice(customer, due=40)
        tenant.pay(partial, "10.00")
        rows = {r["id"]: r for r in tenant.api("GET", "/invoices").json()["items"]}
        assert (rows[late.id]["status"], rows[late.id]["days_overdue"]) == ("Overdue", 1)
        assert (rows[fresh.id]["status"], rows[fresh.id]["payment_state"]) == ("Pending", "Pending")
        assert (rows[partial.id]["status"], rows[partial.id]["payment_state"]) == ("Overdue", "Partially Paid")

        def ids(**params):
            return {r["id"] for r in tenant.api("GET", "/invoices", params=params).json()["items"]}

        assert ids(status="Overdue") == {late.id, partial.id}
        assert ids(status="Pending") == {fresh.id}
        assert ids(search=late.invoice_number.lower()) == {late.id}
        assert ids(customer_id=tenant.customer().id) == set()
        assert ids(start_date=(today() - timedelta(days=5)).isoformat()) == set()

    def test_pdf(self, tenant):
        customer = tenant.customer("Marks & <b>Bold</b> Ltd")
        response = tenant.api("GET", f"/invoices/{tenant.invoice(customer).id}/pdf")
        assert response.headers["content-type"] == "application/pdf"
        assert response.content.startswith(b"%PDF")


class TestPayments:
    def test_partial_then_full_payment(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "1000.00")
        first = tenant.api("POST", "/payments", json=payment_body(invoice.id, "400.00"))
        assert first.status_code == 201
        state = tenant.api("GET", f"/invoices/{invoice.id}").json()
        assert (state["status"], D(state["balance"])) == ("Partially Paid", 600)
        tenant.api("POST", "/payments", json=payment_body(invoice.id, "600.00"))
        state = tenant.api("GET", f"/invoices/{invoice.id}").json()
        assert (state["status"], D(state["balance"]), len(state["payments"])) == ("Paid", 0, 2)
        assert tenant.api("POST", "/payments", json=payment_body(invoice.id, "1.00")).status_code == 409

    @pytest.mark.parametrize("amount", ["0", "-5", "1000.01", "1.001"])
    def test_invalid_amounts_change_nothing(self, tenant, amount):
        invoice = tenant.invoice(tenant.customer(), "1000.00")
        assert tenant.api("POST", "/payments", json=payment_body(invoice.id, amount)).status_code == 422
        assert D(tenant.api("GET", f"/invoices/{invoice.id}").json()["amount_paid"]) == 0

    def test_duplicate_reference_rolls_back(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "1000.00")
        assert tenant.api("POST", "/payments", json=payment_body(invoice.id, "100", "REF-1")).status_code == 201
        assert tenant.api("POST", "/payments", json=payment_body(invoice.id, "100", "REF-1")).status_code == 409
        assert D(tenant.api("GET", f"/invoices/{invoice.id}").json()["amount_paid"]) == 100

    def test_retry_with_the_same_key_is_harmless(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "1000.00")
        headers = {"Idempotency-Key": "retry-key-1"}
        send = lambda amount: tenant.api("POST", "/payments", json=payment_body(invoice.id, amount), headers=headers)  # noqa: E731
        assert send("250.00").json()["id"] == send("250.00").json()["id"]
        assert D(tenant.api("GET", f"/invoices/{invoice.id}").json()["amount_paid"]) == 250
        assert send("300.00").status_code == 409

    def test_cancelled_invoice_and_future_date(self, tenant):
        invoice = tenant.invoice(tenant.customer())
        future = payment_body(invoice.id, "1") | {"payment_date": (today() + timedelta(days=1)).isoformat()}
        assert tenant.api("POST", "/payments", json=future).status_code == 422
        tenant.api("POST", f"/invoices/{invoice.id}/cancel")
        assert tenant.api("POST", "/payments", json=payment_body(invoice.id, "1")).status_code == 409

    def test_void_restores_the_balance_and_keeps_history(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "100.00")
        path = f"/payments/{tenant.pay(invoice, '100.00').id}/void"
        assert tenant.api("POST", path, Role.ACCOUNTANT, json={"reason": "mistake"}).status_code == 403
        assert tenant.api("POST", path, json={"reason": "mistake"}).json()["status"] == "Voided"
        assert tenant.api("POST", path, json={"reason": "mistake"}).status_code == 409
        state = tenant.api("GET", f"/invoices/{invoice.id}").json()
        assert (state["status"], D(state["balance"]), len(state["payments"])) == ("Pending", 100, 1)

    def test_filters_receipt_and_lookup(self, tenant):
        invoice = tenant.invoice(tenant.customer())
        payment = tenant.pay(invoice, "10.00", reference="WIRE-77", method="Cash")
        tenant.pay(invoice, "20.00", days_ago=5)

        def found(**params):
            return [p["id"] for p in tenant.api("GET", "/payments", params=params).json()["items"]]

        assert found(search="wire-77") == found(method="Cash") == found(start_date=today().isoformat()) == [payment.id]
        assert (
            len(found(search=invoice.invoice_number))
            == len(found(status="Completed", customer_id=invoice.customer_id))
            == 2
        )
        assert tenant.api("GET", f"/payments/{payment.id}").json()["transaction_reference"] == "WIRE-77"
        assert tenant.api("GET", f"/payments/{payment.id}/receipt").content.startswith(b"%PDF")


class TestConcurrency:
    """Real threads with separate sessions and connections."""

    @staticmethod
    def run(user_id: int, jobs: list) -> list:
        def work(job):
            with new_session() as db:
                try:
                    return job(RequestContext(db, db.get(User, user_id), get_settings()))
                except AppError as exc:
                    return exc

        with ThreadPoolExecutor(8) as pool:
            return list(pool.map(work, jobs))

    def test_invoice_numbers_stay_unique(self, tenant):
        data = InvoiceIn(**invoice_body(tenant.customer().id))
        results = self.run(
            tenant.users[Role.ADMIN].id, [lambda ctx: InvoiceService(ctx).create(data).invoice_number] * 16
        )
        assert sorted(results) == [f"INV-{today().year}-{n:04d}" for n in range(1, 17)]

    def test_simultaneous_payments_cannot_overpay(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "100.00")
        data = PaymentIn(**payment_body(invoice.id, "60.00"))
        results = self.run(tenant.users[Role.ADMIN].id, [lambda ctx: PaymentService(ctx).record(data).id] * 6)
        assert sum(isinstance(r, int) for r in results) == 1
        tenant.db.expire_all()
        assert tenant.db.get(Invoice, invoice.id).amount_paid == 60

    def test_simultaneous_retries_create_one_payment(self, tenant):
        invoice = tenant.invoice(tenant.customer(), "100.00")
        data = PaymentIn(**payment_body(invoice.id, "10.00"))
        results = self.run(
            tenant.users[Role.ADMIN].id, [lambda ctx: PaymentService(ctx).record(data, "same-key-123").id] * 6
        )
        assert len(set(results)) == 1
        assert tenant.db.query(Payment).filter_by(invoice_id=invoice.id).count() == 1

    def test_simultaneous_retries_create_one_invoice(self, tenant):
        data = InvoiceIn(**invoice_body(tenant.customer().id))
        results = self.run(
            tenant.users[Role.ADMIN].id, [lambda ctx: InvoiceService(ctx).create(data, "same-key-123").id] * 8
        )
        assert len(set(results)) == 1, results
        assert tenant.db.query(Invoice).filter_by(organization_id=tenant.org.id).count() == 1

    def test_simultaneous_retries_create_one_expense(self, tenant):
        data = ExpenseIn(expense_date=today(), category="Rent", vendor="Landlord", amount="10.00")
        results = self.run(
            tenant.users[Role.ADMIN].id, [lambda ctx: ExpenseService(ctx).create(data, "same-key-123").id] * 8
        )
        assert len(set(results)) == 1, results
        assert tenant.db.query(Expense).filter_by(organization_id=tenant.org.id).count() == 1


class TestExpenses:
    BODY = {"expense_date": today().isoformat(), "category": "Marketing", "vendor": "Ad House", "amount": "99.90"}

    def test_crud_and_approval_lock(self, tenant):
        created = tenant.api("POST", "/expenses", Role.ACCOUNTANT, json=self.BODY)
        assert created.status_code == 201
        path = f"/expenses/{created.json()['id']}"
        assert tenant.api("PUT", path, Role.ACCOUNTANT, json=self.BODY | {"amount": "50"}).json()["amount"] == "50.00"
        assert tenant.api("POST", f"{path}/approve", Role.ACCOUNTANT).status_code == 403
        assert tenant.api("POST", f"{path}/approve").json()["status"] == "Approved"
        assert tenant.api("POST", f"{path}/approve").status_code == 409
        assert tenant.api("PUT", path, Role.ACCOUNTANT, json=self.BODY).status_code == 409
        assert tenant.api("DELETE", path, Role.ACCOUNTANT).status_code == 409
        assert tenant.api("DELETE", path).status_code == 204
        assert tenant.api("GET", path).status_code == 404

    @pytest.mark.parametrize(
        "changes", [{"amount": "0"}, {"category": "Yachts"}, {"expense_date": "2999-01-01"}, {"vendor": " "}]
    )
    def test_validation(self, tenant, changes):
        assert tenant.api("POST", "/expenses", json=self.BODY | changes).status_code == 422

    def test_filters_and_analysis(self, tenant):
        tenant.expense("100.00", category="Rent", vendor="Landlord")
        tenant.expense("40.00", days_ago=1, category="Marketing", vendor="Ad House")
        rows = tenant.api("GET", "/expenses", params={"search": "landlord", "category": "Rent"}).json()
        assert rows["total"] == 1
        result = tenant.api("GET", "/expenses/analysis", params={"period": "last_30_days"}).json()
        assert result["total"] == 140
        assert [c["category"] for c in result["by_category"]] == ["Rent", "Marketing"]


class TestIsolation:
    def test_other_organizations_records_do_not_exist(self, tenant, other):
        customer = other.customer()
        invoice = other.invoice(customer)
        payment = other.pay(invoice, "10.00")
        expense = other.expense("5.00")
        paths = [
            f"/customers/{customer.id}",
            f"/invoices/{invoice.id}",
            f"/invoices/{invoice.id}/pdf",
            f"/payments/{payment.id}",
            f"/payments/{payment.id}/receipt",
            f"/expenses/{expense.id}",
        ]
        assert [tenant.api("GET", p).status_code for p in paths] == [404] * len(paths)
        assert tenant.api("POST", "/invoices", json=invoice_body(customer.id)).status_code == 404
        assert tenant.api("POST", "/payments", json=payment_body(invoice.id, "1")).status_code == 404
        assert tenant.api("DELETE", f"/expenses/{expense.id}").status_code == 404
        for collection in ("customers", "invoices", "payments", "expenses"):
            assert tenant.api("GET", f"/{collection}").json()["total"] == 0
        assert tenant.api("GET", "/dashboard/summary").json()["total_invoiced"] == 0


class TestErrors:
    def test_health_docs_and_unknown_route(self, client):
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/docs").status_code == 200
        assert client.get("/api/v1/nothing").status_code == 404

    def test_validation_errors_have_one_shape(self, tenant):
        body = tenant.api("POST", "/customers", json={}).json()
        assert body["code"] == "validation_error"
        assert body["details"][0]["field"]

    def test_unexpected_errors_reveal_nothing(self, tenant, monkeypatch):
        def explode(*_args, **_kwargs):
            raise RuntimeError("secret internal detail")

        monkeypatch.setattr("backend.app.api.routes.customers.CustomerService.list", explode)
        response = tenant.api("GET", "/customers")
        assert response.status_code == 500
        assert "secret" not in response.text

    def test_cors_is_restricted(self, client):
        allowed = client.get("/health", headers={"Origin": "http://localhost:8501"})
        denied = client.get("/health", headers={"Origin": "https://evil.example"})
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:8501"
        assert "access-control-allow-origin" not in denied.headers

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"company_name": ""}, "Company name is required."),
            ({"email": "no-at-sign"}, "Email is not a valid email address."),
            ({"payment_terms_days": 366}, "Payment terms days must be 365 or less."),
            ({"credit_limit": "-1"}, "Credit limit must be 0 or more."),
            ({"credit_limit": "1.001"}, "Credit limit must have at most 2 decimal places."),
        ],
    )
    def test_validation_messages_use_plain_words(self, tenant, change, message):
        body = {"company_name": "Plain Ltd", "customer_name": "A", "email": "plain@example.com"} | change
        response = tenant.api("POST", "/customers", json=body)
        assert (response.status_code, response.json()["message"]) == (422, message)

    def test_validation_message_names_the_invoice_item(self, tenant):
        body = invoice_body(tenant.customer().id)
        body["items"][1]["quantity"] = "0"
        assert (
            tenant.api("POST", "/invoices", json=body).json()["message"] == "Quantity must be greater than 0 (item 2)."
        )
