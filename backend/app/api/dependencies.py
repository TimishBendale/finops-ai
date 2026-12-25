"""Dependency injection: settings, sessions, authentication and list parameters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import ceil
from typing import Annotated, Any

from fastapi import Depends, Header, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from backend.app.core.config import Settings, get_settings
from backend.app.core.errors import AuthenticationError, BusinessRuleError
from backend.app.core.permissions import Permission
from backend.app.database.session import get_db
from backend.app.models import UserSession
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.auth_service import AuthService
from backend.app.services.context import RequestContext
from backend.app.services.export_service import MEDIA_TYPES, ExportFormat, render
from backend.app.services.report_service import Report, file_stem
from backend.app.utils.dates import DateRange, Period

DbSession = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings)]
_bearer = HTTPBearer(auto_error=False, description="Paste the access token returned by /auth/login")


def client_ip(request: Request) -> str:
    """Direct peer address. Forwarded headers are ignored because clients can forge them."""
    return request.client.host[:45] if request.client else ""


@dataclass
class Authenticated:
    """The request context plus the login session behind it."""

    ctx: RequestContext
    session: UserSession


def get_authenticated(
    request: Request,
    db: DbSession,
    settings: AppSettings,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Authenticated:
    """Validate the bearer token."""
    if credentials is None:
        raise AuthenticationError("Please sign in to continue.")
    ip = client_ip(request)
    user, session = AuthService(db, settings, ip).authenticate(credentials.credentials)
    return Authenticated(RequestContext(db, user, settings, ip), session)


def get_context(auth: Annotated[Authenticated, Depends(get_authenticated)]) -> RequestContext:
    """Context for any signed-in user."""
    return auth.ctx


Auth = Annotated[Authenticated, Depends(get_authenticated)]
Context = Annotated[RequestContext, Depends(get_context)]
# Sent by a client that may repeat a request: the repeat returns the first record.
IdempotencyKey = Annotated[str | None, Header(min_length=8, max_length=100)]


def require(permission: Permission) -> Any:
    """Route-level authorization. Services check again, so AI tools are covered too."""

    def check(ctx: Context) -> None:
        ctx.require(permission)

    return Depends(check)


@dataclass
class Paging:
    """Pagination and sorting."""

    page: Annotated[int, Query(ge=1, le=100_000)] = 1
    page_size: Annotated[int, Query(ge=1, le=200)] = 25
    sort_by: Annotated[str | None, Query(max_length=40)] = None
    descending: Annotated[bool, Query()] = True

    def kwargs(self) -> dict[str, Any]:
        """Arguments understood by ``OrgRepository.search``."""
        return vars(self).copy()

    def result(self, rows: list, total: int) -> dict[str, Any]:
        """Page envelope."""
        return {
            "items": rows,
            "total": total,
            "page": self.page,
            "page_size": self.page_size,
            "pages": max(ceil(total / self.page_size), 1),
        }


Pages = Annotated[Paging, Depends()]


def check_sort(paging: Paging, sortable: dict) -> None:
    """Reject unknown sort columns instead of silently ignoring them."""
    if paging.sort_by and paging.sort_by not in sortable:
        raise BusinessRuleError(f"Cannot sort by '{paging.sort_by}'. Use one of: {', '.join(sortable)}.")


def get_range(
    ctx: Context,
    period: Annotated[Period, Query()] = Period.LAST_12_MONTHS,
    start_date: date | None = None,
    end_date: date | None = None,
) -> DateRange:
    """Resolve period query parameters. Explicit dates imply a custom period."""
    if start_date or end_date:
        period = Period.CUSTOM
    try:
        return AnalyticsService(ctx).resolve(period, start_date, end_date)
    except ValueError as exc:
        raise BusinessRuleError(str(exc)) from exc


Range = Annotated[DateRange, Depends(get_range)]


def attachment(content: bytes, media_type: str, filename: str) -> Response:
    """Download response."""
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


def report_response(report: Report, fmt: ExportFormat) -> Any:
    """Return a report as JSON or as a file."""
    if fmt is ExportFormat.JSON:
        return report.as_dict()
    return attachment(render(report, fmt), MEDIA_TYPES[fmt], f"{file_stem(report)}.{fmt.value}")
