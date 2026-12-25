"""Every endpoint, checked for sign-in, role and organization boundaries.

The table below must list every route. Adding an endpoint without deciding who may use it
fails ``test_every_endpoint_is_listed``.
"""

from datetime import datetime, timedelta

import pytest

from backend.app.core.permissions import Role
from backend.app.main import app
from backend.app.models import PendingApproval
from backend.app.utils.dates import today

ANYONE, VIEWER, ACCOUNTANT, ADMIN = None, 0, 1, 2
LEVELS = {Role.VIEWER: VIEWER, Role.ACCOUNTANT: ACCOUNTANT, Role.ADMIN: ADMIN}
MISSING = 999_999
HUGE = 10**30

DAY = today().isoformat()
CUSTOMER = {"customer_name": "Test Contact", "company_name": "Security Test Ltd", "email": "sec@example.com"}
INVOICE = {
    "customer_id": MISSING,
    "issue_date": DAY,
    "due_date": DAY,
    "items": [{"description": "Work", "quantity": "1", "unit_price": "10.00"}],
}
PAYMENT = {"invoice_id": MISSING, "payment_date": DAY, "amount": "1.00", "payment_method": "Cash"}
EXPENSE = {"expense_date": DAY, "category": "Rent", "vendor": "Landlord", "amount": "10.00"}
RECORDS = {"record_ids": [MISSING]}
MATCH = {"bank_transaction_id": MISSING, "invoice_id": MISSING}
USER = {"email": "new@example.com", "full_name": "New User", "password": "Str0ng-Passw0rd", "role": "VIEWER"}

# (method, path): (lowest role allowed, request body)
ENDPOINTS = {
    ("GET", "/health"): (ANYONE, None),
    ("POST", "/auth/register"): (ANYONE, {}),
    ("POST", "/auth/login"): (ANYONE, {}),
    ("POST", "/auth/resume"): (ANYONE, {}),
    ("GET", "/auth/me"): (VIEWER, None),
    ("PUT", "/auth/me"): (VIEWER, {"full_name": "Someone Else"}),
    ("GET", "/auth/sessions"): (VIEWER, None),
    ("POST", "/auth/sessions/revoke-others"): (VIEWER, None),
    ("POST", "/auth/change-password"): (
        VIEWER,
        {"current_password": "Wrong-Passw0rd", "new_password": "An0ther-Passw0rd"},
    ),
    ("POST", "/auth/logout"): (VIEWER, None),
    ("GET", "/dashboard/summary"): (VIEWER, None),
    ("GET", "/dashboard/analytics"): (VIEWER, None),
    ("GET", "/dashboard/cash-flow"): (VIEWER, None),
    ("GET", "/dashboard/health"): (VIEWER, None),
    ("GET", "/collections/priorities"): (VIEWER, None),
    ("GET", "/collections/behaviour"): (VIEWER, None),
    ("GET", "/collections/reminders/{customer_id}"): (VIEWER, None),
    ("GET", "/customers"): (VIEWER, None),
    ("GET", "/customers/export"): (VIEWER, None),
    ("GET", "/customers/{customer_id}"): (VIEWER, None),
    ("POST", "/customers"): (ACCOUNTANT, CUSTOMER),
    ("PUT", "/customers/{customer_id}"): (ACCOUNTANT, CUSTOMER),
    ("DELETE", "/customers/{customer_id}"): (ACCOUNTANT, None),
    ("POST", "/customers/{customer_id}/activate"): (ACCOUNTANT, None),
    ("POST", "/customers/{customer_id}/deactivate"): (ACCOUNTANT, None),
    ("GET", "/invoices"): (VIEWER, None),
    ("GET", "/invoices/export"): (VIEWER, None),
    ("GET", "/invoices/{invoice_id}"): (VIEWER, None),
    ("GET", "/invoices/{invoice_id}/pdf"): (VIEWER, None),
    ("POST", "/invoices"): (ACCOUNTANT, INVOICE),
    ("PUT", "/invoices/{invoice_id}"): (ACCOUNTANT, INVOICE),
    ("DELETE", "/invoices/{invoice_id}"): (ACCOUNTANT, None),
    ("POST", "/invoices/{invoice_id}/issue"): (ACCOUNTANT, None),
    ("POST", "/invoices/{invoice_id}/cancel"): (ACCOUNTANT, None),
    ("GET", "/payments"): (VIEWER, None),
    ("GET", "/payments/export"): (VIEWER, None),
    ("GET", "/payments/{payment_id}"): (VIEWER, None),
    ("GET", "/payments/{payment_id}/receipt"): (VIEWER, None),
    ("POST", "/payments"): (ACCOUNTANT, PAYMENT),
    ("POST", "/payments/{payment_id}/void"): (ADMIN, {"reason": "Entered twice"}),
    ("GET", "/expenses"): (VIEWER, None),
    ("GET", "/expenses/export"): (VIEWER, None),
    ("GET", "/expenses/analysis"): (VIEWER, None),
    ("GET", "/expenses/{expense_id}"): (VIEWER, None),
    ("POST", "/expenses"): (ACCOUNTANT, EXPENSE),
    ("PUT", "/expenses/{expense_id}"): (ACCOUNTANT, EXPENSE),
    ("DELETE", "/expenses/{expense_id}"): (ACCOUNTANT, None),
    ("POST", "/expenses/{expense_id}/approve"): (ADMIN, None),
    ("GET", "/reconciliation/summary"): (ACCOUNTANT, None),
    ("GET", "/reconciliation/template"): (ACCOUNTANT, None),
    ("GET", "/reconciliation/transactions"): (ACCOUNTANT, None),
    ("GET", "/reconciliation/history"): (ACCOUNTANT, None),
    ("GET", "/reconciliation/tie-out"): (ACCOUNTANT, None),
    ("GET", "/reconciliation/tie-out/export"): (ACCOUNTANT, None),
    ("POST", "/reconciliation/import"): (ACCOUNTANT, "file"),
    ("POST", "/reconciliation/analyze"): (ACCOUNTANT, None),
    ("POST", "/reconciliation/match"): (ACCOUNTANT, MATCH),
    ("POST", "/reconciliation/transactions/{transaction_id}/reopen"): (ACCOUNTANT, None),
    ("POST", "/reconciliation/approve"): (ADMIN, RECORDS),
    ("POST", "/reconciliation/reject"): (ACCOUNTANT, RECORDS),
    ("GET", "/reports/{report_type}"): (VIEWER, None),
    ("GET", "/ai/status"): (VIEWER, None),
    ("GET", "/ai/history"): (VIEWER, None),
    ("DELETE", "/ai/history/{session_id}"): (VIEWER, None),
    ("POST", "/ai/chat"): (VIEWER, {"message": "What is my net cash flow?"}),
    ("POST", "/ai/forecast"): (VIEWER, {}),
    ("POST", "/ai/scenario"): (VIEWER, {"collect_overdue": True}),
    ("POST", "/ai/anomalies"): (VIEWER, None),
    ("GET", "/ai/approvals"): (ACCOUNTANT, None),
    ("POST", "/ai/approvals/{approval_id}/decision"): (ADMIN, {"approve": True}),
    ("GET", "/notifications"): (VIEWER, None),
    ("POST", "/notifications/read"): (ACCOUNTANT, None),
    ("GET", "/settings"): (VIEWER, None),
    ("PUT", "/settings"): (ADMIN, {"company_name": "Security Test Ltd"}),
    ("POST", "/settings/invite-code"): (ADMIN, None),
    ("GET", "/users"): (ADMIN, None),
    ("POST", "/users"): (ADMIN, USER),
    ("PUT", "/users/{user_id}"): (ADMIN, {"full_name": "New Name"}),
    ("GET", "/audit-logs"): (ADMIN, None),
}
PROTECTED = [(*key, *value) for key, value in ENDPOINTS.items() if value[0] is not ANYONE]


def fill(path: str, value: int = MISSING) -> str:
    """Put an id (or a report name) into a route template."""
    path = path.replace("{report_type}", "aging")
    return "/".join(str(value) if part.startswith("{") else part for part in path.split("/"))


def body_options(body) -> dict:
    if body == "file":
        return {"files": {"file": ("bank.csv", b"Transaction ID\n1\n", "text/csv")}}
    return {"json": body} if body is not None else {}


def test_every_endpoint_is_listed():
    prefix = "/api/v1"
    routes = {
        (method.upper(), path.removeprefix(prefix))
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }
    assert routes == set(ENDPOINTS)


def test_nothing_is_readable_without_signing_in(client):
    answers = {
        (method, path): client.request(method, f"/api/v1{fill(path)}", **body_options(body)).status_code
        for method, path, _, body in PROTECTED
    }
    assert {key: code for key, code in answers.items() if code != 401} == {}


@pytest.mark.parametrize("role", list(Role))
def test_each_role_can_use_exactly_what_it_should(tenant, role):
    """Compare the real answer of every endpoint with the table."""
    wrong = {}
    for method, path, lowest, body in PROTECTED:
        if path == "/auth/logout":
            continue
        code = tenant.api(method, fill(path), role, **body_options(body)).status_code
        allowed = LEVELS[role] >= lowest
        if (code != 403) != allowed or code >= 500:
            wrong[(method, path)] = code
    assert wrong == {}


def test_ids_of_another_organization_do_not_exist(tenant, other):
    """Every route with an id answers 404 for a record that belongs to someone else."""
    customer = other.customer()
    invoice = other.invoice(customer, "100.00", issued=60, due=30)
    payment = other.pay(invoice, "10.00")
    expense = other.expense("5.00")
    bank = other.bank("90.00", invoice.invoice_number)
    other.api("POST", "/reconciliation/analyze")
    other.api("POST", "/ai/chat", json={"message": "What is my net cash flow?"})
    chat = other.api("GET", "/ai/history").json()["sessions"][0]["id"]
    record = other.api("GET", "/reconciliation/history").json()["items"][0]["id"]
    approval = PendingApproval(
        expires_at=datetime.now() + timedelta(days=1),
        organization_id=other.org.id,
        requested_by_id=other.users[Role.ADMIN].id,
        action_type="approve_reconciliation",
        payload={"record_ids": [record]},
        summary="Approve a match",
    )
    other.db.add(approval)
    other.db.commit()
    ids = {
        "customer_id": customer.id,
        "invoice_id": invoice.id,
        "payment_id": payment.id,
        "expense_id": expense.id,
        "transaction_id": bank.id,
        "session_id": chat,
        "approval_id": approval.id,
        "user_id": other.users[Role.VIEWER].id,
    }
    own = tenant.customer()
    wrong = {}
    for method, path, _, body in PROTECTED:
        name = path.partition("{")[2].partition("}")[0]
        if name not in ids:
            continue
        if body is INVOICE:
            body = INVOICE | {"customer_id": own.id}
        code = tenant.api(method, fill(path, ids[name]), **body_options(body)).status_code
        if code != 404:
            wrong[(method, path)] = code
    assert wrong == {}
    result = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [record]}).json()
    assert result["succeeded"] == []
    other.db.expire_all()
    assert (invoice.amount_paid, approval.status) == (payment.amount, "Pending")


def test_very_large_ids_are_not_server_errors(tenant):
    """A number no database can hold is simply not found (or invalid), never a crash."""
    wrong = {}
    for method, path, _, body in PROTECTED:
        if "{" not in path or "{report_type}" in path:
            continue
        code = tenant.api(method, fill(path, HUGE), **body_options(body)).status_code
        if code not in (404, 422):
            wrong[(method, path)] = code
    for body in (INVOICE | {"customer_id": HUGE}, PAYMENT | {"invoice_id": HUGE}):
        path = "/invoices" if "customer_id" in body else "/payments"
        code = tenant.api("POST", path, json=body).status_code
        if code not in (404, 422):
            wrong[("POST", path)] = code
    for path in (f"/invoices?customer_id={HUGE}", f"/reports/customer-statement?customer_id={HUGE}"):
        code = tenant.api("GET", path).status_code
        if code >= 500:
            wrong[("GET", path)] = code
    code = tenant.api("POST", "/reconciliation/match", json=dict.fromkeys(MATCH, HUGE)).status_code
    if code not in (404, 422):
        wrong[("POST", "/reconciliation/match")] = code
    code = tenant.api("POST", "/reconciliation/approve", json={"record_ids": [HUGE]}).status_code
    if code >= 500:
        wrong[("POST", "/reconciliation/approve")] = code
    assert wrong == {}


@pytest.mark.parametrize("text", ["' OR 1=1 --", "'; DROP TABLE invoices; --", "%", "_", "\\"])
def test_search_text_is_only_ever_text(tenant, text):
    tenant.customer("Plain Company")
    for path in ("/customers", "/invoices", "/payments", "/expenses"):
        response = tenant.api("GET", path, params={"search": text})
        assert response.status_code in (200, 422), (path, response.text)
        if response.status_code == 200:
            assert response.json()["total"] == 0
    assert tenant.api("GET", "/customers").json()["total"] == 1


def test_emoji_search_is_not_an_error(tenant):
    """SQL Server's default collation ignores emoji, so only the absence of an error is portable."""
    assert tenant.api("GET", "/customers", params={"search": "😀" * 50}).status_code == 200


def test_role_changes_apply_to_a_token_already_issued(tenant):
    tenant.headers(Role.ACCOUNTANT)
    assert tenant.api("POST", "/customers", Role.ACCOUNTANT, json=CUSTOMER).status_code == 201
    user = tenant.users[Role.ACCOUNTANT]
    assert tenant.api("PUT", f"/users/{user.id}", json={"role": "VIEWER"}).status_code == 200
    changed = CUSTOMER | {"company_name": "Another Ltd", "email": "another@example.com"}
    assert tenant.api("POST", "/customers", Role.ACCOUNTANT, json=changed).status_code in (401, 403)


def test_passwords_and_hashes_never_leave_the_api(tenant):
    for path in ("/users", "/auth/me", "/audit-logs", "/auth/sessions"):
        text = tenant.api("GET", path).text
        assert "$2b$" not in text
        assert "hashed_password" not in text
        assert "token_hash" not in text
