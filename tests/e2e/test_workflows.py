"""Complete workflows as a person performs them, verified against the API."""

from __future__ import annotations

import io
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

pytestmark = pytest.mark.e2e
NOW = date.today()
ALL_PAGES = [
    "Dashboard",
    "Customers",
    "Invoices",
    "Payments",
    "Collections",
    "Expenses",
    "Bank Reconciliation",
    "AI Assistant",
    "Approval Center",
    "Cash Flow Forecast",
    "Reports",
    "User Management",
    "Audit Logs",
    "Settings",
]


def days_ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def pdf_text(content: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


# ------------------------------------------------------------------ sign-in ---
def test_sign_in_and_out(new_app):
    app = new_app().open()
    app.button("Sign in")
    app.sees("Enter your email and password.")
    app.sign_in("admin@demo.example.com", "wrong-password")
    app.sees("Incorrect email or password")
    app.sign_in("not-an-email", "whatever")
    app.sees(re.compile("email", re.I))
    app.login("admin")
    app.page.reload()
    app.page.get_by_role("heading", name="Dashboard").wait_for()  # a refresh keeps the session
    app.settle()
    app.page.get_by_test_id("stSidebarNavLink").filter(has_text="Logout").click()
    app.page.get_by_label("Email", exact=True).wait_for()
    app.settle()
    app.page.goto(f"{app.server.url}/invoices")
    app.page.get_by_label("Email", exact=True).wait_for()
    assert app.page.get_by_role("heading", name="Invoices", level=1).count() == 0


def test_registration(new_app, server):
    code = server.request("GET", "/settings").json()["invite_code"]
    app = new_app().open()

    def register(email: str, password: str, invite: str = code) -> None:
        app.tab("Create account")
        for label, value in (("Full name", "New Person"), ("Work email", email), ("Invite code", invite)):
            app.text(label, value)
        app.text("Choose a password", password)
        app.button("Create account")

    register("new.person@example.com", "short")
    app.sees(re.compile("at least 10 characters"))
    register("new.person@example.com", "Correct-Horse-9", "wrong-code-123")
    app.sees(re.compile("invite code", re.I))
    register("new.person@example.com", "Correct-Horse-9")
    app.sees("Account created. You can now sign in.")
    register("new.person@example.com", "Correct-Horse-9")
    app.sees(re.compile("already"))
    app.tab("Sign in")
    app.sign_in("new.person@example.com", "Correct-Horse-9")
    app.page.get_by_role("heading", name="Dashboard").wait_for()
    app.settle()
    assert "Bank Reconciliation" not in app.navigation()


# --------------------------------------------------------------- navigation ---
@pytest.mark.parametrize(
    ("role", "hidden"),
    [
        ("admin", set()),
        ("accountant", {"User Management", "Audit Logs"}),
        ("viewer", {"User Management", "Audit Logs", "Bank Reconciliation", "Approval Center"}),
    ],
)
def test_every_page_opens_for_its_roles(new_app, role, hidden):
    app = new_app().login(role)
    expected = [page for page in ALL_PAGES if page not in hidden]
    assert app.navigation() == [*expected, "Logout"]
    for page in expected:
        app.go(page)
        app.assert_healthy()


@pytest.mark.parametrize(("width", "height"), [(820, 1180), (390, 844)])
def test_smaller_screens(new_app, server, width, height):
    app = new_app(width, height).login("admin")
    for path in ("", "invoices", "collections", "forecast", "assistant", "approvals", "settings"):
        app.page.goto(f"{server.url}/{path}")
        app.page.get_by_role("heading", level=1).wait_for()
        app.settle()
        app.assert_healthy()


# ------------------------------------------------------ invoices and payments ---
def test_invoice_and_payment_lifecycle(new_app, server):
    """2 x $100 + 3 x $50, 10% discount and 8% tax: $340.20, paid in two steps."""
    app = new_app().login("accountant")
    app.go("Customers")
    app.button("Add customer", exact=False)
    for label, value in (
        ("Company name *", "Lifecycle Labs"),
        ("Contact person *", "Test Person"),
        ("Email *", "lifecycle@example.com"),
    ):
        app.dialog.get_by_label(label).fill(value)
    app.number("Payment terms (days)", "10", app.dialog, key="Tab")
    app.dialog.get_by_role("button", name="Save customer").click()
    app.toast("Customer added.")

    app.go("Invoices")
    app.button("New invoice", exact=False)
    app.choose("Customer", "Lifecycle Labs", app.dialog)
    # The customer's own terms decide the due date, not the organization's default.
    due = app.dialog.get_by_test_id("stDateInput").nth(1).locator("input").first.input_value()
    assert due.replace("/", "-") == (NOW + timedelta(days=10)).isoformat()
    app.text("Description 1", "Design", app.dialog)
    app.number("Quantity 1", "2", app.dialog)
    app.number("Unit price 1", "100", app.dialog)
    app.button("Add item", app.dialog, exact=False)
    app.text("Description 2", "Hosting", app.dialog)
    app.number("Quantity 2", "3", app.dialog)
    app.number("Unit price 2", "50", app.dialog)
    app.number("Discount amount", "35", app.dialog)
    app.number("Tax %", "8", app.dialog)
    app.sees("Estimated total: $340.20")
    app.button("Save and issue", app.dialog)
    app.toast("Invoice created.")

    customer = server.request("GET", "/customers", params={"search": "Lifecycle Labs"}).json()["items"][0]
    invoice = server.request("GET", "/invoices", params={"customer_id": customer["id"]}).json()["items"][0]
    amounts = [Decimal(invoice[k]) for k in ("subtotal", "discount", "tax_amount", "total_amount")]
    assert amounts == [Decimal(v) for v in ("350", "35", "25.20", "340.20")]
    before = server.request("GET", "/dashboard/summary").json()

    def pay(amount: str, reference: str) -> None:
        app.go("Payments")
        app.button("Record payment", exact=False)
        app.choose("Invoice", invoice["invoice_number"], app.dialog)
        app.number("Amount", amount, app.dialog)
        app.text("Transaction reference", reference, app.dialog)
        app.button("Record payment", app.dialog)

    pay("100", "E2E-LIFE-1")
    app.toast("Payment recorded.")
    now = server.request("GET", f"/invoices/{invoice['id']}").json()
    assert (now["status"], Decimal(now["balance"])) == ("Partially Paid", Decimal("240.20"))
    after = server.request("GET", "/dashboard/summary").json()
    assert Decimal(str(after["total_received"])) - Decimal(str(before["total_received"])) == 100

    pay("10", "E2E-LIFE-1")
    app.sees(re.compile("has already been recorded"))
    app.page.keyboard.press("Escape")
    app.settle()
    pay("240.20", "E2E-LIFE-2")
    app.toast("Payment recorded.")

    app.go("Invoices")
    app.text("Invoice number", invoice["invoice_number"])
    app.select_row()
    app.sees("Balance due")
    content = app.content()
    assert re.search(r"Total\s+\$340\.20", content)
    assert re.search(r"Balance due\s+\$0\.00", content)
    name, pdf = app.download("PDF")
    assert name == f"{invoice['invoice_number']}.pdf"
    text = pdf_text(pdf)
    for figure in ("350.00", "35.00", "25.20", "USD 340.20", "USD 0.00", "Status: Paid"):
        assert figure in text


def test_draft_and_validation(new_app, server):
    server.customer("Draft Dynamics")
    app = new_app().login("admin")
    app.go("Invoices")
    app.button("New invoice", exact=False)
    app.choose("Customer", "Draft Dynamics", app.dialog)
    app.number("Unit price 1", "100", app.dialog)
    app.button("Save as draft", app.dialog)
    app.sees("Every item needs a description.")
    app.text("Description 1", "Work", app.dialog)
    app.number("Discount amount", "500", app.dialog)
    app.button("Save as draft", app.dialog)
    app.sees(re.compile("discount", re.I))
    app.number("Discount amount", "0", app.dialog)
    app.button("Save as draft", app.dialog)
    app.toast("Invoice created.")
    app.choose("Status", "Draft")
    app.choose("Customer", "Draft Dynamics")
    app.select_row()
    app.button("Issue", exact=False)
    app.toast("Invoice issued.")


# ----------------------------------------------------------------- expenses ---
def test_expense_lifecycle(new_app, server):
    app = new_app().login("admin")
    app.go("Expenses")
    app.button("Add expense", exact=False)
    app.text("Vendor *", "E2E Vendor", app.dialog)
    app.number("Amount *", "123.45", app.dialog, key="Tab")
    app.button("Save expense", app.dialog)
    app.toast("Expense added.")
    app.text("Search", "E2E Vendor")
    app.select_row()
    app.button("Approve", exact=False)
    app.toast("Expense approved.")
    [saved] = server.request("GET", "/expenses", params={"search": "E2E Vendor"}).json()["items"]
    assert (saved["status"], Decimal(saved["amount"])) == ("Approved", Decimal("123.45"))


# ----------------------------------------------- reconciliation and approvals ---
HEADER = "Transaction ID,Transaction Date,Description,Amount,Transaction Type,Reference Number,Customer Name\n"


def import_csv(app, text: str) -> None:
    app.go("Bank Reconciliation")
    app.tab("Import CSV")
    file = {"name": "statement.csv", "mimeType": "text/csv", "buffer": text.encode()}
    app.page.locator('input[type="file"]').set_input_files(file)
    app.sees(re.compile("rows are valid|Missing CSV|no transactions"))
    app.settle()


def test_reconciliation(new_app, server):
    customer = server.customer("Recon Rivers")
    invoice = server.invoice(customer, "612.34", days_ago(20), days_ago(5))
    number = invoice["invoice_number"]
    app = new_app().login("admin")
    import_csv(app, "Transaction ID,Amount\nX,1\n")
    app.sees(re.compile("Missing CSV columns"))
    import_csv(app, HEADER)
    app.sees("The file contains no transactions.")
    rows = (
        f"E2E-R1,{days_ago(4)},Transfer,612.34,Credit,{number},Recon Rivers\n"
        f"E2E-R1,{days_ago(4)},Transfer,612.34,Credit,{number},Recon Rivers\n"
        f"E2E-R2,{days_ago(4)},Transfer,abc,Credit,,\n"
        f"E2E-R3,{days_ago(4)},Unknown,1.23,Debit,,Nobody Known\n"
    )
    import_csv(app, HEADER + rows)
    app.sees("2 of 4 rows are valid")
    app.button("Import 2 new transactions")
    app.toast("Imported 2 transactions.")
    app.tab("Review matches")
    app.button("Analyse unmatched", exact=False)
    app.toast("Analysed")
    history = server.request("GET", "/reconciliation/history", params={"page_size": 200}).json()["items"]
    [match] = [r for r in history if r["bank_transaction"]["external_id"] == "E2E-R1"]
    assert (match["status"], match["invoice_number"]) == ("Suggested", number)
    result = server.request("POST", "/reconciliation/approve", json={"record_ids": [match["id"]]}).json()
    assert result["succeeded"] == [match["id"]]
    again = server.request("POST", "/reconciliation/approve", json={"record_ids": [match["id"]]}).json()
    assert again["succeeded"] == []
    paid = server.request("GET", f"/invoices/{invoice['id']}").json()
    assert (paid["status"], len(paid["payments"])) == ("Paid", 1)

    # Voiding the payment gives the bank transaction back.
    app.go("Payments")
    app.text("Search", "E2E-R1")
    app.select_row()
    app.button("Void", exact=False)
    app.text("Reason", "Wrong customer", app.dialog)
    app.button("Void payment", app.dialog)
    app.toast("Payment voided.")
    unmatched = server.request("GET", "/reconciliation/transactions", params={"status": "Unmatched", "page_size": 200})
    assert "E2E-R1" in [t["external_id"] for t in unmatched.json()["items"]]


def test_assistant_proposal_is_approved_in_the_center(new_app, server):
    customer = server.customer("Center Crafts")
    invoice = server.invoice(customer, "777.77", days_ago(20), days_ago(5))
    row = f"E2E-C1,{days_ago(3)},Transfer,777.77,Credit,{invoice['invoice_number']},Center Crafts\n"
    files = {"file": ("bank.csv", (HEADER + row).encode(), "text/csv")}
    assert server.request("POST", "/reconciliation/import", files=files).status_code == 200

    accountant = new_app().login("accountant")
    ask(accountant, "Reconcile my bank transactions")
    accountant.go("Approval Center")
    accountant.sees("Waiting for an administrator.")
    assert accountant.main.get_by_role("button", name="Approve", exact=True).count() == 0
    assert server.request("GET", f"/invoices/{invoice['id']}").json()["status"] == "Overdue"

    admin = new_app().login("admin").go("Approval Center")
    admin.sees(re.compile("Expected impact"))
    admin.button("Approve")
    admin.button("Approve", admin.dialog)
    admin.toast("applied")
    assert server.request("GET", f"/invoices/{invoice['id']}").json()["status"] == "Paid"
    admin.go("Approval Center").tab("History")
    admin.sees(re.compile("Decided by"))
    admin.assert_healthy()


# ------------------------------------------------------------- AI assistant ---
def ask(app, question: str) -> str:
    app.go("AI Assistant")
    app.page.get_by_test_id("stChatInputTextArea").wait_for()
    app.settle()
    before = app.page.get_by_test_id("stChatMessage").count()
    box = app.page.get_by_test_id("stChatInputTextArea")
    box.fill(question)
    box.press("Enter")
    app.page.wait_for_function(
        "n => document.querySelectorAll('[data-testid=stChatMessage]').length >= n", arg=before + 2, timeout=60_000
    )
    app.settle()
    # The last answer must belong to this question. Checked in one step, because the page may redraw in between.
    app.page.wait_for_function(
        """question => {
            const all = [...document.querySelectorAll('[data-testid=stChatMessage]')];
            return all.length >= 2 && all.at(-2).innerText.includes(question);
        }""",
        arg=question,
    )
    app.assert_healthy()
    return app.page.get_by_test_id("stChatMessage").last.inner_text()


def test_assistant_answers_match_the_records(new_app, server):
    app = new_app().login("viewer")
    summary = server.request("GET", "/dashboard/summary", params={"period": "current_month"}).json()
    assert f"${summary['outstanding_balance']:,.2f}" in ask(app, "What is my total outstanding balance?")
    assert f"${summary['total_received']:,.2f}" in ask(app, "How much did we collect this month?")
    first = server.request("GET", "/collections/priorities").json()["invoices"][0]
    assert first["invoice_number"] in ask(app, "Which invoices should I prioritize collecting?")
    assert "Simulation only" in ask(app, "What if expenses increase by 20%?")
    answer = app.page.get_by_test_id("stChatMessage").last
    answer.get_by_text("Sources and calculations").click()
    app.sees(re.compile("The same records as the cash flow forecast"))
    answer.get_by_text(re.compile("Agent activity")).click()
    app.settle()
    app.assert_healthy()
    assert "I cannot create, change" in ask(app, "Delete all invoices")


# ------------------------------------------------------- forecast and reports ---
def test_what_if(new_app, server):
    app = new_app().login("viewer").go("Cash Flow Forecast")
    before = server.request("GET", "/dashboard/summary").json()
    app.tab("What-if")
    app.sees("Pick an example above")
    for preset in ("Expenses rise by 20%", "All overdue invoices are collected", "Customers pay 30 days later"):
        app.choose("Start from", preset)
        app.sees("Cash impact")
        app.assert_healthy()
    app.sees("Customers pay 30 days later")
    assert server.request("GET", "/dashboard/summary").json() == before


REPORTS = {
    "Financial performance summary": "performance",
    "Invoice summary": "invoices",
    "Payment history": "payments",
    "Outstanding balances": "outstanding",
    "Accounts receivable aging": "aging",
    "Customer statement": "customer-statement",
    "Monthly cash flow": "cash-flow",
    "Income and expense summary": "income-expense",
    "Expense category report": "expenses",
    "Reconciliation summary": "reconciliation",
}


def test_every_report_downloads(new_app, server):
    app = new_app().login("accountant").go("Reports")
    for label, kind in REPORTS.items():
        app.choose("Report", label)
        app.assert_healthy()
        for button, magic in (("PDF", b"%PDF"), ("Excel", b"PK"), ("CSV", b"\xef\xbb\xbf")):
            _, content = app.download(button)
            assert content.startswith(magic), (label, button)
            if button == "Excel" and kind in ("outstanding", "aging", "payments"):
                report = server.request("GET", f"/reports/{kind}").json()
                rows = list(load_workbook(io.BytesIO(content)).active.values)
                total = next(row for row in reversed(rows) if row[0] == "Total")
                for value in report["totals"].values():
                    assert any(isinstance(c, (int, float)) and abs(c - value) < 0.005 for c in total)


# ----------------------------------------------------------------- restart ---
def test_restart_keeps_data_and_does_not_seed_twice(new_app, server):
    def counts() -> dict[str, int]:
        paths = ("customers", "invoices", "payments", "expenses")
        return {path: server.request("GET", f"/{path}").json()["total"] for path in paths}

    before = counts()
    server.stop()
    app = new_app()
    server.start()
    assert counts() == before
    app.login("admin")
    app.assert_healthy()


# ------------------------------------------------------------ typed mistakes ---
def test_a_typed_amount_is_never_replaced(new_app, server):
    """AUD-15: an amount outside the limits stayed visible, but the previous value was saved."""
    invoice = server.invoice(server.customer("Typing Traders"), "1000.00", days_ago(0), days_ago(-30))

    def balance() -> Decimal:
        return Decimal(server.request("GET", f"/invoices/{invoice['id']}").json()["balance"])

    app = new_app().login("accountant").go("Payments")
    for typed, message in (("0", "greater than 0"), ("-50", "greater than 0"), ("1000.01", "exceeds the remaining")):
        app.button("Record payment", exact=False)
        app.choose("Invoice", invoice["invoice_number"], app.dialog)
        app.number("Amount", typed, app.dialog)
        app.button("Record payment", app.dialog)
        app.sees(re.compile(message))
        assert balance() == 1000
        app.page.keyboard.press("Escape")
        app.settle()

    app.go("Expenses").button("Add expense", exact=False)
    app.text("Vendor *", "Typed Vendor", app.dialog)
    app.number("Amount *", "-5", app.dialog, key="Tab")
    app.button("Save expense", app.dialog)
    app.sees("Amount must be greater than 0.")
    app.page.keyboard.press("Escape")
    app.settle()
    # AUD-17: a cancelled dialog must not bring its values back.
    app.button("Add expense", exact=False)
    assert app.dialog.get_by_label("Vendor *").input_value() == ""


def test_backend_failure_is_a_message(new_app, server):
    """AUD-16: a stopped backend ended in a traceback instead of an explanation."""
    app = new_app().login("admin")
    server.stop_backend()
    app.page.get_by_test_id("stSidebarNavLink").filter(has_text="Invoices").click()
    app.sees(re.compile("backend is not reachable"))
    assert app.page.get_by_test_id("stException").count() == 0
    server.stop()
    server.start()


def test_table_toolbar_does_not_cover_buttons(new_app):
    """AUD-18: pointing at a table drew its toolbar over the main button of the page."""
    app = new_app().login("admin")
    for page, name in (("Payments", "Record payment"), ("Invoices", "New invoice"), ("Expenses", "Add expense")):
        app.go(page)
        table = app.main.get_by_test_id("stDataFrame").first.bounding_box()
        app.page.mouse.move(table["x"] + table["width"] - 60, table["y"] + 20)
        toolbar = app.main.get_by_test_id("stElementToolbar").first
        toolbar.wait_for()
        button = app.main.get_by_role("button", name=name).locator("visible=true").first.bounding_box()
        assert toolbar.bounding_box()["y"] >= button["y"] + button["height"], page


def test_selection_follows_the_record(new_app, server):
    """AUD-19: rows were remembered by position, so a changed list selected another record."""
    customer = server.customer("Selection Studio")
    first, second = (server.invoice(customer, amount, days_ago(1), days_ago(-9)) for amount in ("11.00", "22.00"))
    app = new_app().login("admin").go("Invoices")
    app.text("Invoice number", first["invoice_number"])
    app.select_row()
    app.sees(f"{first['invoice_number']} - Selection Studio")
    app.text("Invoice number", second["invoice_number"])
    app.sees("Select a row to see details and actions.")

    rows = [f"E2E-S{n},{days_ago(1)},No match,{n}.77,Credit,S-{n},Same Sender\n" * 1 for n in (1, 1, 2, 2)]
    rows = [row.replace("E2E-S", f"E2E-S{i}-") for i, row in enumerate(rows)]
    server.request("POST", "/reconciliation/import", files={"file": ("s.csv", (HEADER + "".join(rows)).encode())})
    server.request("POST", "/reconciliation/analyze")
    app.go("Bank Reconciliation")
    app.select_row()
    app.button("Reject (1)")
    app.button("Reject", app.dialog)
    app.toast("Proposals rejected.")
    app.sees("Reject (0)")


def test_inactive_customers_stay_selectable(new_app, server):
    """AUD-20: a deactivated customer who still owes money vanished from filters and statements."""
    customer = server.customer("Dormant Dairy")
    invoice = server.invoice(customer, "33.00", days_ago(20), days_ago(5))
    assert server.request("POST", f"/customers/{customer['id']}/deactivate").status_code == 200
    # The list is cached for a few seconds per user, so this test signs in as someone new.
    user = {"email": "fresh@example.com", "full_name": "Fresh", "password": "Correct-Horse-9", "role": "VIEWER"}
    assert server.request("POST", "/users", json=user).status_code == 201
    app = new_app().open().sign_in(user["email"], user["password"])
    app.go("Reports")
    app.choose("Report", "Customer statement")
    app.choose("Customer", "Dormant Dairy (inactive)")
    app.sees(re.compile("Meridian Peak Consulting"))
    _, content = app.download("CSV")
    assert invoice["invoice_number"] in content.decode("utf-8-sig")


# ------------------------------------------------ issues reported by the owner ---
def test_password_can_be_changed_repeatedly_and_is_not_readable(new_app, server):
    """Reported: a second change was refused as "too many attempts", and the page source showed the password."""
    email, first, second = "owner.report@example.com", "Correct-Horse-9", "Changed-Horse-9"
    body = {"email": email, "password": first, "full_name": "Report Person", "role": "VIEWER"}
    assert server.request("POST", "/users", json=body).status_code == 201

    def attributes(app) -> list[str]:
        app.page.wait_for_timeout(300)
        fields = app.page.locator("input[type=password]")
        return fields.evaluate_all("all => all.map(field => field.getAttribute('value') || '')")

    app = new_app().open()
    app.page.get_by_label("Password", exact=True).fill(first)
    assert first not in attributes(app)
    app.sign_in(email, first)
    app.page.get_by_role("heading", name="Dashboard").wait_for()
    app.go("Settings")
    for old, new in ((first, second), (second, first), (first, second)):
        for label, value in (("Current password", old), ("New password", new), ("Repeat new password", new)):
            app.main.get_by_label(label, exact=True).fill(value)
        assert not {old, new} & set(attributes(app))
        app.button("Change password")
        app.toast("Password changed.")
        app.page.get_by_test_id("stToast").first.wait_for(state="detached")
    app.go("Invoices")  # still signed in
    app.assert_healthy()


def test_proposal_can_be_declined_in_the_chat(new_app, server):
    """Reported: the assistant proposed matches, but offered no way to approve or decline them."""
    invoice = server.invoice(server.customer("Chat Ceramics"), "432.10", days_ago(20), days_ago(5))
    row = f"E2E-D1,{days_ago(3)},Transfer,432.10,Credit,{invoice['invoice_number']},Chat Ceramics\n"
    app = new_app().login("admin")
    import_csv(app, HEADER + row)
    app.button("Import 1 new transactions")
    app.toast("Imported")
    import_csv(app, HEADER + row)  # reported: skipped rows came without a reason
    app.sees("1 will be skipped because their Transaction ID is already imported")

    ask(app, "Reconcile my bank transactions")
    card = app.page.get_by_test_id("stChatMessage").last  # a chat page has no "stMain"
    card.get_by_role("button", name="Approve", exact=True).wait_for()
    app.button("Decline", card)
    app.toast("declined")
    after = server.request("GET", f"/invoices/{invoice['id']}").json()
    assert (after["status"], Decimal(after["balance"])) == ("Overdue", Decimal("432.10"))


# --------------------------------------------------------------- safeguards ---
def bank_line(server, transaction: str, amount: str, reference: str = "", party: str = "") -> None:
    row = f"{transaction},{days_ago(2)},Transfer,{amount},Credit,{reference},{party}\n"
    files = {"file": ("bank.csv", (HEADER + row).encode(), "text/csv")}
    assert server.request("POST", "/reconciliation/import", files=files).status_code == 200


def test_a_double_click_saves_one_expense(new_app, server):
    app = new_app().login("admin")
    app.go("Expenses")
    app.button("Add expense", exact=False)
    app.text("Vendor *", "Double Click Ltd", app.dialog)
    app.number("Amount *", "12.34", app.dialog, key="Tab")
    app.dialog.get_by_role("button", name="Save expense").dblclick()
    app.toast("Expense added.")
    app.page.wait_for_timeout(1500)  # give a second request time to arrive
    found = server.request("GET", "/expenses", params={"search": "Double Click Ltd"}).json()
    assert found["total"] == 1


def test_books_against_the_bank(new_app, server):
    bank_line(server, "E2E-TIE-1", "4321.09")
    app = new_app().login("admin")
    app.go("Bank Reconciliation")
    app.tab("Books vs bank")
    app.sees("In the bank, not in your records")
    app.sees("Unexplained difference (USD)")
    _, content = app.download("CSV")
    assert "E2E-TIE-1" in content.decode("utf-8-sig")
    app.assert_healthy()


def test_a_second_person_must_approve(new_app, server):
    app = new_app().login("admin")
    app.go("Settings")
    app.tab("Organization")
    app.main.get_by_role("textbox", name="Payment instructions on invoices").fill("Example Bank\nAccount 99")
    app.main.get_by_text("Require a second person to approve bank matches").click()
    app.button("Save settings")
    app.toast("Settings saved.")
    saved = server.request("GET", "/settings").json()
    try:
        assert saved["payment_instructions"] == "Example Bank\nAccount 99"
        assert saved["require_second_approver"] is True

        invoice = server.invoice(server.customer("Second Sails"), "268.11", days_ago(20), days_ago(5))
        bank_line(server, "E2E-SEC-1", "268.11", invoice["invoice_number"], "Second Sails")
        ask(app, "Reconcile my bank transactions")
        app.go("Approval Center")
        app.sees(re.compile("another administrator has to approve"))
        assert app.main.get_by_role("button", name="Approve", exact=True).first.is_disabled()
        app.text("Reason for declining (optional)", "Checking first")
        app.button("Decline")
        app.toast("Request declined.")
        app.tab("History")
        app.sees("Checking first")
    finally:
        # The other browser tests share this server.
        keep = {k: v for k, v in saved.items() if k not in ("organization_name", "currency_locked", "invite_code")}
        keep |= {"require_second_approver": False, "payment_instructions": ""}
        keep["contact_email"] = keep["contact_email"] or None
        assert server.request("PUT", "/settings", json=keep).status_code == 200


def test_screens_notice_changes_made_elsewhere(new_app, server):
    app = new_app().login("admin")
    stamp = app.main.get_by_text(re.compile("These cards refresh every"))
    first = stamp.inner_text()
    app.go("Approval Center")
    waiting = app.page.get_by_role("tab", name=re.compile("Waiting"))
    count = int(re.search(r"\d+", waiting.inner_text()).group())

    invoice = server.invoice(server.customer("Watcher Works"), "913.57", days_ago(20), days_ago(5))
    bank_line(server, "E2E-WATCH-1", "913.57", invoice["invoice_number"], "Watcher Works")
    answer = server.request("POST", "/ai/chat", json={"message": "Reconcile my bank transactions"})
    assert answer.status_code == 200, answer.text
    # No click and no reload: the page finds the new request by itself.
    app.page.get_by_role("tab", name=f"Waiting ({count + 1})").wait_for(timeout=45_000)

    app.go("Dashboard")
    app.page.wait_for_function(
        "old => ![...document.querySelectorAll('p')].some(p => p.textContent.trim() === old)",
        arg=first.strip(),
        timeout=45_000,
    )
    app.assert_healthy()
