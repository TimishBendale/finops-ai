"""Users, settings, audit logs and notifications."""

from datetime import date, datetime, time

from fastapi import APIRouter
from sqlalchemy import select, update

from backend.app.api.dependencies import Context, Pages, require
from backend.app.core.permissions import Permission as P
from backend.app.models import AuditLog, Notification
from backend.app.repositories import OrgRepository
from backend.app.schemas.auth import SettingsOut, SettingsUpdate, UserCreate, UserOut, UserUpdate
from backend.app.schemas.common import Message, Page, RecordId
from backend.app.schemas.operations import AuditLogOut, NotificationOut
from backend.app.services.auth_service import SettingsService, UserAdminService

router = APIRouter()


class AuditRepository(OrgRepository[AuditLog]):
    """Read access to the audit trail."""

    model = AuditLog


@router.get("/users", response_model=list[UserOut], tags=["Users"], dependencies=[require(P.USER_MANAGE)])
def list_users(ctx: Context):
    """All users of your organization."""
    return UserAdminService(ctx).list()


@router.post("/users", response_model=UserOut, status_code=201, tags=["Users"], dependencies=[require(P.USER_MANAGE)])
def create_user(data: UserCreate, ctx: Context):
    """Create a user with any role."""
    return UserAdminService(ctx).create(data)


@router.put("/users/{user_id}", response_model=UserOut, tags=["Users"], dependencies=[require(P.USER_MANAGE)])
def update_user(user_id: RecordId, data: UserUpdate, ctx: Context):
    """Change name, role or active state."""
    return UserAdminService(ctx).update(user_id, data)


@router.get("/settings", response_model=SettingsOut, tags=["Settings"])
def read_settings(ctx: Context):
    """Organization settings."""
    return SettingsService(ctx).read()


@router.put("/settings", response_model=SettingsOut, tags=["Settings"], dependencies=[require(P.SETTINGS_MANAGE)])
def update_settings(data: SettingsUpdate, ctx: Context):
    """Change organization settings."""
    return SettingsService(ctx).update(data)


@router.post(
    "/settings/invite-code", response_model=SettingsOut, tags=["Settings"], dependencies=[require(P.SETTINGS_MANAGE)]
)
def rotate_invite(ctx: Context):
    """Replace the invite code used for self-registration."""
    return SettingsService(ctx).rotate_invite_code()


@router.get("/audit-logs", response_model=Page[AuditLogOut], tags=["Audit"], dependencies=[require(P.AUDIT_READ)])
def audit_logs(
    ctx: Context,
    paging: Pages,
    search: str | None = None,
    action: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Audit trail, newest first."""
    conditions = []
    if search:
        conditions.append(AuditLog.user_email.icontains(search, autoescape=True))
    if action:
        conditions.append(AuditLog.action.startswith(action, autoescape=True))
    if start_date:
        conditions.append(AuditLog.created_at >= datetime.combine(start_date, time.min))
    if end_date:
        conditions.append(AuditLog.created_at <= datetime.combine(end_date, time(23, 59, 59)))
    rows, total = AuditRepository(ctx.db, ctx.org_id).search(conditions, page=paging.page, page_size=paging.page_size)
    return paging.result(rows, total)


@router.get("/notifications", response_model=list[NotificationOut], tags=["Notifications"])
def notifications(ctx: Context, unread_only: bool = False):
    """Latest notifications of the organization."""
    statement = select(Notification).where(Notification.organization_id == ctx.org_id)
    if unread_only:
        statement = statement.where(Notification.is_read == False)  # noqa: E712 - SQL expression
    return list(ctx.db.scalars(statement.order_by(Notification.id.desc()).limit(20)))


@router.post(
    "/notifications/read", response_model=Message, tags=["Notifications"], dependencies=[require(P.INVOICE_WRITE)]
)
def mark_read(ctx: Context):
    """Mark every notification as read."""
    with ctx.transaction() as db:
        db.execute(update(Notification).where(Notification.organization_id == ctx.org_id).values(is_read=True))
    return {"message": "Notifications marked as read."}
