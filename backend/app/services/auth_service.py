"""Registration, login, sessions, user management and organization settings."""

from __future__ import annotations

import hashlib
import math
import secrets
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.errors import (
    AuthenticationError,
    BusinessRuleError,
    ConflictError,
    NotFoundError,
)
from backend.app.core.permissions import ROLE_PERMISSIONS, Permission, Role
from backend.app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from backend.app.models import (
    AuditLog,
    BankTransaction,
    Expense,
    Invoice,
    OrganizationSettings,
    User,
    UserSession,
)
from backend.app.schemas.auth import (
    ProfileOut,
    RegisterRequest,
    SettingsOut,
    SettingsUpdate,
    UserCreate,
    UserUpdate,
)
from backend.app.services.context import RequestContext
from backend.app.services.health_service import DEFAULT_WEIGHTS
from backend.app.utils.dates import utcnow

MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=5)
_INVALID = "Incorrect email or password."
# Compared against when the account does not exist, so timing reveals nothing.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16), rounds=12)
_ENDED = "This session has ended. Please sign in again."


def _digest(resume_token: str) -> str:
    # The token is 256 random bits, so a fast hash is enough (unlike a password).
    return hashlib.sha256(resume_token.encode()).hexdigest()


def build_profile(user: User) -> ProfileOut:
    """Profile including the permissions the UI uses to build navigation."""
    data = {name: getattr(user, name) for name in ProfileOut.model_fields if hasattr(user, name)}
    return ProfileOut(
        **data,
        organization_name=user.organization.name,
        currency_code=user.organization.settings.currency_code,
        permissions=sorted(p.value for p in ROLE_PERMISSIONS[Role(user.role)]),
    )


class IssuedSession(NamedTuple):
    """What a sign-in or resume hands to the client."""

    user: User
    access_token: str
    expires_at: datetime
    resume_token: str | None
    resume_expires_at: datetime | None


class AuthService:
    """Unauthenticated operations and token validation."""

    def __init__(self, db: Session, settings: Settings, ip_address: str = "") -> None:
        self.db = db
        self.settings = settings
        self.ip = ip_address

    def _by_email(self, email: str) -> User | None:
        return self.db.scalar(select(User).where(User.email == email.strip().lower()))

    def _audit(self, user: User, action: str) -> None:
        self.db.add(
            AuditLog(
                organization_id=user.organization_id,
                user_id=user.id,
                user_email=user.email,
                action=action,
                entity_type="user",
                entity_id=user.id,
                details={},
                ip_address=self.ip,
            )
        )

    def register(self, data: RegisterRequest) -> User:
        """Create a VIEWER in the organization that issued the invite code.

        The role is fixed here, never read from the request, so public sign-up
        cannot grant privileges; an admin may promote the user later.
        """
        org_settings = self.db.scalar(
            select(OrganizationSettings).where(OrganizationSettings.invite_code == data.invite_code)
        )
        if org_settings is None:
            raise BusinessRuleError("The invite code is not valid. Ask your administrator for one.")
        if self._by_email(data.email):
            raise ConflictError("An account with this email already exists.")
        user = User(
            organization_id=org_settings.organization_id,
            email=data.email.lower(),
            full_name=data.full_name,
            hashed_password=hash_password(data.password, self.settings.bcrypt_rounds),
            role=Role.VIEWER.value,
        )
        self.db.add(user)
        try:
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError("An account with this email already exists.") from exc
        self._audit(user, "user.registered")
        self.db.commit()
        return user

    def login(self, email: str, password: str) -> IssuedSession:
        """Verify credentials and open a session."""
        user = self._by_email(email)
        if user is None:
            verify_password(password, _DUMMY_HASH)
            raise AuthenticationError(_INVALID)
        now = utcnow()
        if user.locked_until and user.locked_until > now:
            minutes = math.ceil((user.locked_until - now).total_seconds() / 60)
            raise AuthenticationError(f"Too many failed attempts. Try again in {minutes} min.")
        if not verify_password(password, user.hashed_password):
            user.failed_login_count += 1
            if user.failed_login_count >= MAX_FAILED_LOGINS:
                user.locked_until = now + LOCKOUT
                user.failed_login_count = 0
            self._audit(user, "auth.login_failed")
            self.db.commit()
            raise AuthenticationError(_INVALID)
        if not user.is_active:
            raise AuthenticationError("This account is deactivated. Contact your administrator.")
        token, jti, expires = create_access_token(self.settings, user.id)
        user.failed_login_count = 0
        user.locked_until = None
        user.last_login_at = now
        session = UserSession(user_id=user.id, jti=jti, expires_at=expires)
        resume_token = None
        if self.settings.resume_session_hours:
            resume_token = secrets.token_urlsafe(32)
            session.resume_hash = _digest(resume_token)
            session.resume_expires_at = now + timedelta(hours=self.settings.resume_session_hours)
        self.db.add(session)
        self._audit(user, "auth.login")
        self.db.commit()
        return IssuedSession(user, token, expires, resume_token, session.resume_expires_at)

    def resume(self, resume_token: str) -> IssuedSession:
        """Exchange a resume token for a new JWT and a new resume token.

        The server session stays the same, so logging out still ends every tab,
        and the deadline set at sign-in is never extended.
        """
        now = utcnow()
        old_hash = _digest(resume_token)
        session = self.db.scalar(select(UserSession).where(UserSession.resume_hash == old_hash))
        if session is None or session.revoked_at is not None or session.resume_expires_at <= now:
            raise AuthenticationError(_ENDED)
        user = self.db.get(User, session.user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("This account is not active.")
        lifetime = min(timedelta(minutes=self.settings.access_token_expire_minutes), session.resume_expires_at - now)
        token, _, expires = create_access_token(self.settings, user.id, lifetime, jti=session.jti)
        replacement = secrets.token_urlsafe(32)
        # Compare-and-swap: of two simultaneous requests only one may use a token.
        claimed = self.db.execute(
            update(UserSession)
            .where(UserSession.id == session.id, UserSession.resume_hash == old_hash)
            .values(resume_hash=_digest(replacement), expires_at=expires)
        )
        if claimed.rowcount != 1:
            self.db.rollback()
            raise AuthenticationError(_ENDED)
        self._audit(user, "auth.session_resumed")
        self.db.commit()
        return IssuedSession(user, token, expires, replacement, session.resume_expires_at)

    def authenticate(self, token: str) -> tuple[User, UserSession]:
        """Resolve a bearer token to an active user with a live session."""
        claims = decode_access_token(self.settings, token)
        session = self.db.scalar(select(UserSession).where(UserSession.jti == claims.jti))
        if session is None or session.revoked_at is not None or session.user_id != claims.user_id:
            raise AuthenticationError(_ENDED)
        user = self.db.get(User, claims.user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("This account is not active.")
        return user, session


class AccountService:
    """Operations of a signed-in user on their own account."""

    def __init__(self, ctx: RequestContext, session: UserSession) -> None:
        self.ctx = ctx
        self.session = session

    def logout(self) -> None:
        """Revoke the current session."""
        with self.ctx.transaction():
            self.session.revoked_at = utcnow()
            self.ctx.audit("auth.logout", "user", self.ctx.user.id)

    def sessions(self) -> list[dict]:
        """Active sessions of the user."""
        rows = self.ctx.db.scalars(
            select(UserSession)
            .where(
                UserSession.user_id == self.ctx.user.id,
                UserSession.revoked_at.is_(None),
                or_(UserSession.expires_at > utcnow(), UserSession.resume_expires_at > utcnow()),
            )
            .order_by(UserSession.created_at.desc())
        )
        return [
            {
                "id": row.id,
                "created_at": row.created_at,
                "expires_at": row.expires_at,
                "is_current": row.id == self.session.id,
            }
            for row in rows
        ]

    def revoke_other_sessions(self) -> None:
        """Sign out everywhere else."""
        with self.ctx.transaction():
            self._revoke_others()
            self.ctx.audit("auth.sessions_revoked", "user", self.ctx.user.id)

    def _revoke_others(self) -> None:
        revoke_sessions(self.ctx.db, self.ctx.user.id, keep_id=self.session.id)

    def update_profile(self, full_name: str) -> User:
        """Change the display name."""
        with self.ctx.transaction():
            self.ctx.user.full_name = full_name
            self.ctx.audit("user.profile_updated", "user", self.ctx.user.id)
        return self.ctx.user

    def change_password(self, current: str, new: str) -> None:
        """Change the password and revoke all other sessions."""
        user = self.ctx.user
        if not verify_password(current, user.hashed_password):
            raise BusinessRuleError("The current password is incorrect.")
        if current == new:
            raise BusinessRuleError("The new password must be different from the current one.")
        with self.ctx.transaction():
            user.hashed_password = hash_password(new, self.ctx.settings.bcrypt_rounds)
            self._revoke_others()
            self.ctx.audit("auth.password_changed", "user", user.id)


def revoke_sessions(db: Session, user_id: int, keep_id: int | None = None) -> None:
    """Revoke a user's live sessions, optionally keeping one."""
    statement = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    if keep_id is not None:
        statement = statement.where(UserSession.id != keep_id)
    db.execute(statement.values(revoked_at=utcnow()))


class UserAdminService:
    """User management for administrators."""

    def __init__(self, ctx: RequestContext) -> None:
        ctx.require(Permission.USER_MANAGE)
        self.ctx = ctx

    def list(self) -> list[User]:
        """All users of the organization."""
        return list(
            self.ctx.db.scalars(select(User).where(User.organization_id == self.ctx.org_id).order_by(User.full_name))
        )

    def create(self, data: UserCreate) -> User:
        """Create a user with any role."""
        user = User(
            organization_id=self.ctx.org_id,
            email=data.email.lower(),
            full_name=data.full_name,
            hashed_password=hash_password(data.password, self.ctx.settings.bcrypt_rounds),
            role=data.role.value,
        )
        try:
            with self.ctx.transaction() as db:
                db.add(user)
                db.flush()
                self.ctx.audit("user.created", "user", user.id, role=user.role)
        except IntegrityError as exc:
            raise ConflictError("An account with this email already exists.") from exc
        return user

    def update(self, user_id: int, data: UserUpdate) -> User:
        """Change name, role or active flag; the last admin is protected."""
        user = self.ctx.db.scalar(select(User).where(User.id == user_id, User.organization_id == self.ctx.org_id))
        if user is None:
            raise NotFoundError(f"User {user_id} was not found.")
        changes = data.model_dump(exclude_none=True)
        loses_admin = user.role == Role.ADMIN and (
            changes.get("role", Role.ADMIN) != Role.ADMIN or changes.get("is_active") is False
        )
        if loses_admin and user.id == self.ctx.user.id:
            raise BusinessRuleError("You cannot remove your own administrator access.")
        if loses_admin and self._active_admins() <= 1:
            raise BusinessRuleError("The organization needs at least one active administrator.")
        with self.ctx.transaction() as db:
            for key, value in changes.items():
                setattr(user, key, value.value if isinstance(value, Role) else value)
            if changes.get("is_active") is False:
                revoke_sessions(db, user.id)
            self.ctx.audit("user.updated", "user", user.id, **changes)
        return user

    def _active_admins(self) -> int:
        return self.ctx.db.scalar(
            select(func.count()).where(
                User.organization_id == self.ctx.org_id,
                User.role == Role.ADMIN.value,
                User.is_active == True,  # noqa: E712 - SQL Server has no IS TRUE
            )
        )


class SettingsService:
    """Organization preferences."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx

    def read(self) -> SettingsOut:
        """Current settings; the invite code is shown to admins only."""
        row = self.ctx.org_settings
        data = {name: getattr(row, name) for name in SettingsOut.model_fields if hasattr(row, name)}
        data["organization_name"] = self.ctx.user.organization.name
        data["currency_locked"] = self._has_amounts()
        data["health_weights"] = DEFAULT_WEIGHTS | (row.health_weights or {})
        if not self.ctx.can(Permission.SETTINGS_MANAGE):
            data["invite_code"] = None
        return SettingsOut(**data)

    def update(self, data: SettingsUpdate) -> SettingsOut:
        """Persist new settings."""
        self.ctx.require(Permission.SETTINGS_MANAGE)
        changes = data.model_dump()
        changes["contact_email"] = changes["contact_email"] or ""
        for optional in ("health_weights", "require_second_approver", "payment_instructions"):
            if changes[optional] is None:
                del changes[optional]
        if changes["currency_code"] != self.ctx.base_currency and self._has_amounts():
            raise ConflictError(
                "The currency cannot change once invoices, expenses or bank transactions exist, "
                "because their totals are stored in it."
            )
        before = self.ctx.org_settings.payment_instructions
        with self.ctx.transaction():
            for key, value in changes.items():
                setattr(self.ctx.org_settings, key, value)
            self.ctx.audit("settings.updated", "organization", self.ctx.org_id, **changes)
            if changes.get("payment_instructions", before) != before:
                self._report_new_instructions(before, changes["payment_instructions"])
        return self.read()

    def _report_new_instructions(self, old: str, new: str) -> None:
        """Changed payment details are how invoice fraud starts, so everyone is told."""
        self.ctx.audit("settings.payment_instructions_changed", "organization", self.ctx.org_id, old=old, new=new)
        self.ctx.notify(
            "security",
            "Payment instructions changed",
            f"{self.ctx.user.full_name} changed where invoices ask customers to pay. "
            "If you did not expect this, check Settings now.",
        )

    def _has_amounts(self) -> bool:
        return any(
            self.ctx.db.scalar(select(model.id).where(model.organization_id == self.ctx.org_id).limit(1))
            for model in (Invoice, Expense, BankTransaction)
        )

    def rotate_invite_code(self) -> SettingsOut:
        """Invalidate the current invite code and issue a new one."""
        self.ctx.require(Permission.SETTINGS_MANAGE)
        with self.ctx.transaction():
            self.ctx.org_settings.invite_code = secrets.token_urlsafe(12)
            self.ctx.audit("settings.invite_rotated", "organization", self.ctx.org_id)
        return self.read()
