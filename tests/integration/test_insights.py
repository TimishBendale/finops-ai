"""Health score, what-if scenarios, collection priorities, approval center and agent evidence."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from backend.app.core.permissions import Role
from backend.app.database.base import Base
from backend.app.utils.dates import add_months, today


def exact(value) -> Decimal:
    """Amount from JSON, where these endpoints use numbers with two decimals."""
    return Decimal(str(value))


def totals(db, org_id):
    """Row count per table plus the sums that matter, to prove that nothing changed."""
    db.expire_all()
    result = {}
    for table in Base.metadata.sorted_tables:
        if table.name in (
            "invoices",
            "payments",
            "expenses",
            "customers",
            "bank_transactions",
            "reconciliation_records",
        ):
            mine = table.c.organization_id == org_id
            result[table.name] = db.scalar(select(func.count()).select_from(table).where(mine))
            for column in ("amount", "amount_paid", "total_amount"):
                if column in table.c:
                    result[f"{table.name}.{column}"] = db.scalar(select(func.sum(table.c[column])).where(mine))
    return result


@pytest.fixture
def history(tenant):
    """A reliable customer, a late one, a newcomer, and six months of cash movements."""
    late, good, new = (tenant.customer(n) for n in ("Late Ltd", "Good GmbH", "New Co"))
    for issued in (150, 120, 100):
        tenant.pay(tenant.invoice(late, "100.00", issued=issued, due=issued - 30), "100.00", days_ago=issued - 60)
        tenant.pay(tenant.invoice(good, "100.00", issued=issued, due=issued - 30), "100.00", days_ago=issued - 25)
    invoices = {
        "late": tenant.invoice(late, "500.00", issued=75, due=45),
        "good": tenant.invoice(good, "500.00", issued=75, due=45),
        "new": tenant.invoice(new, "1000.00", issued=40, due=10),
        "current": tenant.invoice(new, "50.00"),
    }
    return tenant, invoices


class TestCollections:
    def test_behaviour(self, history):
        tenant, _ = history
        rows = {r["customer"]: r for r in tenant.api("GET", "/collections/behaviour").json()["customers"]}
        assert rows.keys() == {"Late Ltd", "Good GmbH"}
        # Late Ltd paid 30 days after each due date, Good GmbH 5 days before.
        assert (rows["Late Ltd"]["average_delay_days"], rows["Late Ltd"]["on_time_pct"]) == (30.0, 0.0)
        assert (rows["Good GmbH"]["average_delay_days"], rows["Good GmbH"]["on_time_pct"]) == (-5.0, 100.0)
        assert (rows["Late Ltd"]["pattern"], rows["Good GmbH"]["pattern"]) == ("Consistently late", "Reliable")

    def test_priorities(self, history):
        tenant, invoices = history
        result = tenant.api("GET", "/collections/priorities", Role.VIEWER).json()
        scores = {r["invoice_number"]: r["score"] for r in result["invoices"]}
        # amount + age + history, worked out by hand; the invoice that is not due is absent
        assert scores == {
            invoices["late"].invoice_number: 20 + 18 + 25,
            invoices["new"].invoice_number: 40 + 4 + 12,
            invoices["good"].invoice_number: 20 + 18 + 0,
        }
        assert [r["priority"] for r in result["invoices"]] == ["High", "Medium", "Medium"]
        assert Decimal(result["total_overdue"]) == 2000

    def test_voided_payments_do_not_count(self, tenant):
        customer = tenant.customer()
        for _ in range(3):
            payment = tenant.pay(tenant.invoice(customer, "10.00", issued=60, due=30), "10.00")
            tenant.api("POST", f"/payments/{payment.id}/void", json={"reason": "test"})
        assert tenant.api("GET", "/collections/behaviour").json()["customers"] == []

    def test_other_organizations_see_nothing(self, history, other):
        assert other.api("GET", "/collections/priorities").json()["count"] == 0
        assert other.api("GET", "/collections/behaviour").json()["count"] == 0


class TestHealthScore:
    def test_empty_books_have_no_score(self, tenant):
        result = tenant.api("GET", "/dashboard/health").json()
        assert (result["score"], result["grade"]) == (None, "Not enough data")
        assert "not a credit rating" in result["disclaimer"]

    def test_score_matches_a_manual_calculation(self, tenant):
        a, b = tenant.customer("A"), tenant.customer("B")
        tenant.pay(tenant.invoice(a, "600.00", issued=60, due=30), "600.00", days_ago=30)
        tenant.invoice(b, "400.00", issued=60, due=30)
        tenant.invoice(b, "600.00")
        factors = {f["key"]: f for f in tenant.api("GET", "/dashboard/health").json()["factors"]}
        # 600 of 1,000 due was paid: 60% scores 0. 400 of 1,000 open is overdue: 40% of a 60..0 scale is 33.
        # B holds 1,000 of 1,600 invoiced: 62.5% on a 70..20 scale is 15.
        assert {k: f["score"] for k, f in factors.items()} == {
            "collection_rate": 0,
            "overdue_ratio": 33,
            "cash_flow_stability": None,
            "expense_trend": None,
            "customer_concentration": 15,
        }
        # Weights 30, 25 and 10 remain: (0*30 + 33*25 + 15*10) / 65 = 15
        assert tenant.api("GET", "/dashboard/health").json()["score"] == 15

    def test_cash_flow_and_expense_factors(self, tenant):
        for back in range(1, 7):
            when = add_months(today(), -back)
            tenant.expense("130.00" if back <= 3 else "100.00", when=when)
        factors = {f["key"]: f for f in tenant.api("GET", "/dashboard/health").json()["factors"]}
        assert factors["cash_flow_stability"]["score"] == 0
        assert factors["expense_trend"]["value"] == 30
        assert factors["expense_trend"]["score"] == 0

    def test_weights_are_configurable(self, history):
        tenant, _ = history
        settings = tenant.api("GET", "/settings").json()
        assert settings["health_weights"]["collection_rate"] == 30
        only = dict.fromkeys(settings["health_weights"], 0) | {"overdue_ratio": 50}
        body = {k: v for k, v in settings.items() if k not in ("organization_name", "currency_locked", "invite_code")}
        body |= {"health_weights": only, "contact_email": None}
        assert tenant.api("PUT", "/settings", json=body).status_code == 200
        result = tenant.api("GET", "/dashboard/health").json()
        factor = next(f for f in result["factors"] if f["key"] == "overdue_ratio")
        assert result["score"] == factor["score"]
        assert factor["effective_weight"] == 100.0
        nothing = body | {"health_weights": dict.fromkeys(only, 0)}
        assert tenant.api("PUT", "/settings", json=nothing).status_code == 422
        assert tenant.api("PUT", "/settings", Role.ACCOUNTANT, json=body).status_code == 403
        # Leaving the weights out keeps them.
        assert tenant.api("PUT", "/settings", json=body | {"health_weights": None}).json()["health_weights"] == only


class TestScenario:
    @pytest.mark.parametrize(
        "change",
        [
            {"expense_change_pct": 20},
            {"revenue_change_pct": -15},
            {"payment_delay_days": 30},
            {"collect_overdue": True},
            {"monthly_expense_change": -5000},
        ],
    )
    def test_simulations_never_change_records(self, history, change):
        tenant, _ = history
        for back in (1, 2, 3):
            tenant.expense("9000.00", when=add_months(today(), -back))
        before = totals(tenant.db, tenant.org.id)
        response = tenant.api("POST", "/ai/scenario", Role.VIEWER, json=change)
        assert response.status_code == 200, response.text
        result = response.json()
        assert totals(tenant.db, tenant.org.id) == before
        assert "Simulation only" in result["notice"]
        last = result["comparison"][-1]
        assert exact(result["cash_impact"]) == exact(last["scenario"]) - exact(last["current"])

    def test_expense_change_matches_a_manual_calculation(self, tenant):
        for back in (1, 2, 3):
            tenant.expense("3044.00", when=add_months(today(), -back))
        # 3,044 per month is 100 a day; 20% more over 30 days costs another 600.
        body = {"expense_change_pct": 20, "horizon_days": 30}
        assert Decimal(tenant.api("POST", "/ai/scenario", json=body).json()["cash_impact"]) == -600
        body = {"monthly_expense_change": -5000, "horizon_days": 30}
        result = tenant.api("POST", "/ai/scenario", json=body).json()
        assert Decimal(result["cash_impact"]) == 3000  # expenses stop at zero
        assert any("below zero" in a for a in result["assumptions"])

    def test_current_side_equals_the_forecast(self, history):
        tenant, _ = history
        forecast = tenant.api("POST", "/ai/forecast", json={"horizon_days": 60}).json()
        body = {"collect_overdue": True, "horizon_days": 60}
        scenario = tenant.api("POST", "/ai/scenario", json=body).json()
        assert scenario["current"]["closing_balance"] == forecast["closing_balance"]

    @pytest.mark.parametrize("body", [{}, {"expense_change_pct": -101}, {"horizon_days": 91}, {"organization_id": 1}])
    def test_invalid_scenarios(self, tenant, body):
        assert tenant.api("POST", "/ai/scenario", json=body).status_code == 422


class TestApprovalCenter:
    @pytest.fixture
    def request_id(self, tenant):
        invoice = tenant.invoice(tenant.customer("Acme Tools"), "400.00")
        tenant.bank("400.00", invoice.invoice_number, "Acme Tools")
        body = {"message": "Reconcile my bank transactions"}
        answer = tenant.api("POST", "/ai/chat", Role.ACCOUNTANT, json=body).json()
        return answer["pending_approvals"][0]["id"]

    def _all(self, tenant, role=Role.ADMIN):
        return tenant.api("GET", "/ai/approvals", role, params={"include_decided": True}).json()

    def test_evidence_and_impact(self, tenant, request_id):
        [item] = tenant.api("GET", "/ai/approvals").json()
        assert (item["id"], item["status"], item["requested_by"]) == (request_id, "Pending", "Accountant User")
        assert item["impact"]["payments_to_record"] == 1
        assert Decimal(item["impact"]["amounts"]["USD"]) == 400
        assert item["evidence"][0]["reasons"]

    def test_history_after_approval(self, tenant, request_id):
        path = f"/ai/approvals/{request_id}/decision"
        assert tenant.api("POST", path, Role.ACCOUNTANT, json={"approve": True}).status_code == 403
        assert tenant.api("POST", path, json={"approve": True}).json()["succeeded"]
        assert tenant.api("POST", path, json={"approve": True}).status_code == 409
        assert tenant.api("GET", "/ai/approvals").json() == []
        [item] = self._all(tenant)
        assert (item["status"], item["decided_by"]) == ("Approved", "Admin User")
        assert item["result"] == {"applied": 1, "failed": []}
        assert item["impact"]["payments_to_record"] == 1  # what was estimated, not what is left

    def test_a_failed_match_is_reported(self, tenant, request_id):
        """AUD-11: the page said "Approved and applied" even when no match could be applied."""
        [item] = tenant.api("GET", "/ai/approvals").json()
        tenant.api("POST", f"/invoices/{item['evidence'][0]['invoice_id']}/cancel")
        result = tenant.api("POST", f"/ai/approvals/{request_id}/decision", json={"approve": True}).json()
        assert result["succeeded"] == []
        assert self._all(tenant)[0]["result"]["applied"] == 0
        assert "cancelled" in self._all(tenant)[0]["result"]["failed"][0]

    def test_access(self, tenant, other, request_id):
        assert tenant.api("GET", "/ai/approvals", Role.VIEWER).status_code == 403
        assert self._all(other) == []


class TestAgentEvidence:
    def test_trace_and_evidence(self, history):
        tenant, _ = history
        body = {"message": "Which invoices should I prioritize collecting?"}
        answer = tenant.api("POST", "/ai/chat", Role.VIEWER, json=body).json()
        [tool] = [t for t in answer["trace"] if t.get("tool")]
        assert (tool["agent"], tool["tool"]) == ("overdue_agent", "prioritize_collections")
        assert (tool["records"], tool["status"]) == (3, "Completed")
        assert all(isinstance(t["ms"], int) for t in answer["trace"])
        [evidence] = answer["evidence"]
        assert evidence["records"] == 3
        assert len(evidence["references"]) == 3

    @pytest.mark.parametrize(
        ("question", "expected"),
        [
            ("Which customers consistently pay late?", "Late Ltd"),
            ("How reliably does Good GmbH pay on time?", "reliable"),
            ("How healthy are our finances?", "not a credit rating"),
            ("What if all overdue invoices are collected?", "Simulation only"),
            ("What if it rains?", "Tell me what should change"),
            ("Show customers with outstanding above $900", "**1 customer(s)**"),
            ("Show unpaid invoices above $400", "**3 matching invoices** with $2,000.00"),
            ("How much does Zzyzx Corp owe?", "No customer matching 'Zzyzx Corp'"),
            ("What is the expected cash in 90 days?", "in 90 days is"),
            ("Show customers with outstanding above $5,000", "No customer has an outstanding balance above $5,000.00"),
        ],
    )
    def test_answers(self, history, question, expected):
        tenant, _ = history
        assert expected in tenant.api("POST", "/ai/chat", json={"message": question}).json()["answer"]

    def test_one_expense_category(self, tenant):
        tenant.expense("70.00", category="Rent")
        tenant.expense("900.00", category="Salaries")
        answer = tenant.api("POST", "/ai/chat", json={"message": "How much did we spend on rent this month?"}).json()
        assert answer["answer"].startswith("Rent expenses")
        assert "**$70.00** (1 records)" in answer["answer"]

    def test_quarter_report_counts_only_that_quarter(self, tenant):
        """The threshold applies to open invoices issued in the previous calendar quarter."""
        quarter = add_months(today().replace(day=1), -((today().month - 1) % 3))
        inside, outside = (quarter - add_months(quarter, -1)).days, (today() - quarter).days
        customer = tenant.customer("Norwind")
        tenant.invoice(customer, "3000.00", issued=(today() - quarter).days + inside, due=0)
        tenant.invoice(customer, "9000.00", issued=outside, due=0)
        body = {"message": "Generate a report of customers with outstanding above $2,000 for the previous quarter"}
        answer = tenant.api("POST", "/ai/chat", json=body).json()["answer"]
        assert "$3,000.00" in answer
        assert "9,000" not in answer
