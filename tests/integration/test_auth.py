"""Authentication, sessions, roles and user administration."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from backend.app.core.config import get_settings
from backend.app.core.permissions import Role
from backend.app.core.security import create_access_token
from backend.app.models import UserSession
from backend.app.utils.dates import utcnow
from tests.conftest import PASSWORD


def register(tenant, **changes):
    body = {
        "email": f"new-{tenant.org.id}@example.com",
        "full_name": "New Person",
        "password": "Another-Pass-1",
        "invite_code": tenant.settings.invite_code,
    } | changes
    return tenant.client.post("/api/v1/auth/register", json=body)


class TestRegistration:
    def test_new_user_is_a_viewer_of_the_inviting_organization(self, tenant):
        response = register(tenant)
        assert response.status_code == 201
        assert response.json()["role"] == "VIEWER"
        assert response.json()["organization_id"] == tenant.org.id
        assert "password" not in response.text

    def test_role_cannot_be_requested(self, tenant):
        assert register(tenant, role="ADMIN").status_code == 422

    def test_invalid_invite_code(self, tenant):
        assert register(tenant, invite_code="not-a-real-code").status_code == 422

    def test_duplicate_email(self, tenant):
        assert register(tenant).status_code == 201
        assert register(tenant).status_code == 409

    def test_weak_password_is_rejected_and_not_echoed(self, tenant):
        response = register(tenant, password="weakpass")
        assert response.status_code == 422
        assert "weakpass" not in response.text


class TestLogin:
    def test_success_returns_profile_and_permissions(self, tenant):
        body = {"email": tenant.users[Role.ADMIN].email.upper(), "password": PASSWORD}
        data = tenant.client.post("/api/v1/auth/login", json=body).json()
        assert data["user"]["role"] == "ADMIN"
        assert "user:manage" in data["user"]["permissions"]

    def test_wrong_password_and_unknown_user_look_the_same(self, tenant):
        url = "/api/v1/auth/login"
        wrong = tenant.client.post(url, json={"email": tenant.users[Role.ADMIN].email, "password": "nope"})
        unknown = tenant.client.post(url, json={"email": "nobody@example.com", "password": "nope"})
        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()

    def test_account_locks_after_repeated_failures(self, tenant):
        email = tenant.users[Role.VIEWER].email
        for _ in range(5):
            tenant.client.post("/api/v1/auth/login", json={"email": email, "password": "nope"})
        response = tenant.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert response.status_code == 401
        assert "Too many" in response.json()["message"]


class TestTokens:
    def test_missing_and_garbage_tokens(self, client):
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer x.y.z"}).status_code == 401

    def test_expired_token(self, tenant):
        user = tenant.users[Role.ADMIN]
        token, jti, expires = create_access_token(get_settings(), user.id, timedelta(seconds=-1))
        tenant.db.add(UserSession(user_id=user.id, jti=jti, expires_at=expires))
        tenant.db.commit()
        response = tenant.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
        assert "expired" in response.json()["message"]

    def test_valid_signature_without_session_is_rejected(self, tenant):
        token, _, _ = create_access_token(get_settings(), tenant.users[Role.ADMIN].id)
        assert tenant.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    def test_logout_revokes_the_token(self, tenant):
        assert tenant.api("GET", "/auth/me").status_code == 200
        assert tenant.api("POST", "/auth/logout").status_code == 200
        assert tenant.api("GET", "/auth/me").status_code == 401


class TestAccount:
    def test_change_password_signs_out_other_sessions(self, tenant):
        old = tenant.headers()
        tenant.tokens.clear()
        body = {"current_password": PASSWORD, "new_password": "Fresh-Passw0rd-9"}
        assert tenant.api("POST", "/auth/change-password", json=body).status_code == 200
        assert tenant.api("GET", "/auth/me").status_code == 200
        assert tenant.client.get("/api/v1/auth/me", headers=old).status_code == 401
        email = tenant.users[Role.ADMIN].email
        assert tenant.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code == 401

    def test_change_password_checks(self, tenant):
        body = {"current_password": "wrong", "new_password": "Fresh-Passw0rd-9"}
        assert tenant.api("POST", "/auth/change-password", json=body).status_code == 422
        body = {"current_password": PASSWORD, "new_password": PASSWORD}
        assert tenant.api("POST", "/auth/change-password", json=body).status_code == 422

    def test_profile_and_sessions(self, tenant):
        assert tenant.api("PUT", "/auth/me", json={"full_name": "Renamed"}).json()["full_name"] == "Renamed"
        tenant.headers()
        tenant.tokens.clear()
        sessions = tenant.api("GET", "/auth/sessions").json()
        assert len(sessions) == 2
        assert sum(s["is_current"] for s in sessions) == 1
        tenant.api("POST", "/auth/sessions/revoke-others")
        assert len(tenant.api("GET", "/auth/sessions").json()) == 1


CUSTOMER = {"customer_name": "A", "company_name": "B", "email": "a@b-company.com"}


class TestResume:
    def login(self, tenant, role=Role.ADMIN):
        body = {"email": tenant.users[role].email, "password": PASSWORD}
        return tenant.client.post("/api/v1/auth/login", json=body).json()

    def resume(self, tenant, token):
        return tenant.client.post("/api/v1/auth/resume", json={"resume_token": token})

    def me(self, tenant, access_token):
        return tenant.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access_token}"}).status_code

    def test_resume_rotates_and_keeps_other_tabs_signed_in(self, tenant):
        first = self.login(tenant)
        second = self.resume(tenant, first["resume_token"]).json()
        assert second["resume_token"] != first["resume_token"]
        assert second["resume_expires_at"] == first["resume_expires_at"]
        assert self.me(tenant, first["access_token"]) == self.me(tenant, second["access_token"]) == 200

    def test_a_token_works_once(self, tenant):
        token = self.login(tenant)["resume_token"]
        assert self.resume(tenant, token).status_code == 200
        assert self.resume(tenant, token).status_code == 401

    def test_only_a_hash_is_stored(self, tenant):
        token = self.login(tenant)["resume_token"]
        stored = tenant.db.scalars(select(UserSession.resume_hash)).all()
        assert token not in stored

    def test_logout_ends_every_token_of_the_session(self, tenant):
        first = self.login(tenant)
        second = self.resume(tenant, first["resume_token"]).json()
        headers = {"Authorization": f"Bearer {first['access_token']}"}
        tenant.client.post("/api/v1/auth/logout", headers=headers)
        assert self.me(tenant, second["access_token"]) == 401
        assert self.resume(tenant, second["resume_token"]).status_code == 401

    def test_expired_and_deactivated(self, tenant):
        first = self.login(tenant)
        tenant.db.execute(update(UserSession).values(resume_expires_at=utcnow() - timedelta(seconds=1)))
        tenant.db.commit()
        assert self.resume(tenant, first["resume_token"]).status_code == 401
        viewer = self.login(tenant, Role.VIEWER)
        tenant.api("PUT", f"/users/{tenant.users[Role.VIEWER].id}", json={"is_active": False})
        assert self.resume(tenant, viewer["resume_token"]).status_code == 401

    def test_can_be_switched_off(self, tenant, monkeypatch):
        monkeypatch.setattr(get_settings(), "resume_session_hours", 0)
        assert self.login(tenant)["resume_token"] is None


@pytest.mark.parametrize(
    ("role", "method", "path", "body", "expected"),
    [
        (Role.VIEWER, "GET", "/customers", None, 200),
        (Role.VIEWER, "GET", "/dashboard/summary", None, 200),
        (Role.VIEWER, "GET", "/reports/aging", None, 200),
        (Role.VIEWER, "POST", "/customers", CUSTOMER, 403),
        (Role.VIEWER, "POST", "/reconciliation/analyze", None, 403),
        (Role.VIEWER, "GET", "/reconciliation/history", None, 403),
        (Role.VIEWER, "GET", "/reports/reconciliation", None, 403),
        (Role.VIEWER, "GET", "/audit-logs", None, 403),
        (Role.ACCOUNTANT, "POST", "/customers", CUSTOMER, 201),
        (Role.ACCOUNTANT, "POST", "/reconciliation/analyze", None, 200),
        (Role.ACCOUNTANT, "POST", "/reconciliation/approve", {"record_ids": [1]}, 403),
        (Role.ACCOUNTANT, "GET", "/users", None, 403),
        (Role.ACCOUNTANT, "GET", "/audit-logs", None, 403),
        (Role.ADMIN, "GET", "/users", None, 200),
        (Role.ADMIN, "GET", "/audit-logs", None, 200),
    ],
)
def test_role_permissions(tenant, role, method, path, body, expected):
    assert tenant.api(method, path, role, json=body).status_code == expected


class TestAdministration:
    def test_admin_manages_users(self, tenant):
        body = {
            "email": f"staff-{tenant.org.id}@example.com",
            "full_name": "Staff",
            "password": "Str0ng-Enough",
            "role": "ACCOUNTANT",
        }
        created = tenant.api("POST", "/users", json=body)
        assert created.status_code == 201
        assert tenant.api("POST", "/users", json=body).status_code == 409
        path = f"/users/{created.json()['id']}"
        assert tenant.api("PUT", path, json={"role": "VIEWER"}).json()["role"] == "VIEWER"
        assert len(tenant.api("GET", "/users").json()) == 4

    def test_deactivation_ends_sessions(self, tenant):
        viewer = tenant.users[Role.VIEWER]
        assert tenant.api("GET", "/auth/me", Role.VIEWER).status_code == 200
        tenant.api("PUT", f"/users/{viewer.id}", json={"is_active": False})
        assert tenant.api("GET", "/auth/me", Role.VIEWER).status_code == 401
        body = {"email": viewer.email, "password": PASSWORD}
        assert tenant.client.post("/api/v1/auth/login", json=body).status_code == 401

    def test_admin_cannot_lock_themselves_out(self, tenant):
        path = f"/users/{tenant.users[Role.ADMIN].id}"
        assert tenant.api("PUT", path, json={"role": "VIEWER"}).status_code == 422

    def test_other_organizations_users_are_invisible(self, tenant, other):
        path = f"/users/{other.users[Role.VIEWER].id}"
        assert tenant.api("PUT", path, json={"role": "ADMIN"}).status_code == 404

    def test_settings_and_invite_code(self, tenant):
        assert tenant.api("GET", "/settings", Role.VIEWER).json()["invite_code"] is None
        old = tenant.api("GET", "/settings").json()["invite_code"]
        assert tenant.api("POST", "/settings/invite-code").json()["invite_code"] != old
        body = {
            "currency_code": "EUR",
            "default_tax_rate": "19",
            "default_payment_terms_days": 14,
            "fiscal_year_start_month": 4,
            "opening_cash_balance": "-100.00",
            "low_cash_threshold": "50",
        }
        assert tenant.api("PUT", "/settings", json=body).json()["currency_code"] == "EUR"
        assert tenant.api("PUT", "/settings", Role.ACCOUNTANT, json=body).status_code == 403

    def test_audit_log_and_notifications(self, tenant):
        invoice = tenant.invoice(tenant.customer())
        tenant.pay(invoice, "10.00")
        actions = [r["action"] for r in tenant.api("GET", "/audit-logs").json()["items"]]
        assert {"auth.login", "invoice.created", "payment.recorded"} <= set(actions)
        filtered = tenant.api(
            "GET",
            "/audit-logs",
            params={"action": "payment", "search": "admin", "start_date": "2020-01-01", "end_date": "2099-01-01"},
        )
        assert [r["action"] for r in filtered.json()["items"]] == ["payment.recorded"]
        assert (
            tenant.api("GET", "/notifications", params={"unread_only": True}).json()[0]["title"] == "Payment received"
        )
        tenant.api("POST", "/notifications/read")
        assert tenant.api("GET", "/notifications", params={"unread_only": True}).json() == []
