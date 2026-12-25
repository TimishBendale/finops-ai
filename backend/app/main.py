"""FastAPI application factory."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app import __version__
from backend.app.api.dependencies import DbSession
from backend.app.api.routes import (
    administration,
    ai,
    auth,
    collections,
    customers,
    dashboard,
    expenses,
    invoices,
    payments,
    reconciliation,
    reports,
)
from backend.app.core.config import get_settings
from backend.app.core.errors import AppError
from backend.app.core.logging_config import configure_logging
from backend.app.schemas.common import ErrorBody

logger = logging.getLogger("finops.api")


def _explain(error: dict) -> str:
    """A validation problem in the words of the form, without the rejected input."""
    context = error.get("ctx", {})
    text = {
        "missing": "is required",
        "greater_than": f"must be greater than {context.get('gt')}",
        "greater_than_equal": f"must be {context.get('ge')} or more",
        "less_than": f"must be less than {context.get('lt')}",
        "less_than_equal": f"must be {context.get('le')} or less",
        "string_too_long": f"must have at most {context.get('max_length')} characters",
        "decimal_max_places": f"must have at most {context.get('decimal_places')} decimal places",
        "decimal_max_digits": "is too large",
        "decimal_whole_digits": "is too large",
    }.get(error["type"])
    if error["type"] == "string_too_short":
        least = context.get("min_length")
        text = "is required" if least == 1 else f"must have at least {least} characters"
    if error["type"] == "value_error" and "email address" in error["msg"]:
        text = "is not a valid email address"
    names = [str(part) for part in error["loc"] if part not in ("body", "query", "path")]
    if text is None or not names:
        return ": ".join([*names[-1:], error["msg"].removeprefix("Value error, ")])
    name = names[-1].replace("_", " ").capitalize()
    row = next((int(part) + 1 for part in names if part.isdigit()), None)
    return f"{name} {text}" + (f" (item {row})" if row else "")


def _error(status: int, code: str, message: str, details: list | None = None) -> JSONResponse:
    body = ErrorBody(code=code, message=message, details=details).model_dump(exclude_none=True)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(body, status_code=status, headers=headers)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.require_jwt_secret()
    logger.info("Started: database=%s ai_mode=%s", settings.database_type, settings.ai_mode)
    yield


def create_app() -> FastAPI:
    """Build and configure the application."""
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title="FinOps AI API",
        version=__version__,
        description="Agentic Financial Operations Platform. Sign in at `/api/v1/auth/login`, then use "
        "**Authorize** with the returned access token.",
        lifespan=_lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        """Add a request id, basic hardening headers and one structured log line."""
        request_id, started = uuid.uuid4().hex[:12], time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        logger.info(
            "%s %s",
            request.method,
            request.url.path,  # the query string may contain personal data
            extra={
                "extra_fields": {
                    "request_id": request_id,
                    "status": response.status_code,
                    "ms": round((time.perf_counter() - started) * 1000),
                }
            },
        )
        return response

    @app.exception_handler(AppError)
    async def app_error(_request: Request, exc: AppError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # Rejected input is not echoed back because it may contain a password.
        details = [
            {
                "field": ".".join(str(p) for p in e["loc"] if p != "body"),
                "message": e["msg"].removeprefix("Value error, "),
            }
            for e in exc.errors()
        ]
        summary = "; ".join(_explain(e) for e in exc.errors()[:3])
        summary = summary if summary.endswith(".") else f"{summary}."
        return _error(422, "validation_error", summary, details)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error("Database error: %s", type(exc).__name__, exc_info=exc)
        return _error(503, "database_error", "The database is temporarily unavailable. Please try again.")

    @app.exception_handler(Exception)
    async def unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled error", exc_info=exc)
        return _error(500, "internal_error", "An unexpected error occurred.")

    api = APIRouter(prefix="/api/v1")
    for module in (
        auth,
        customers,
        invoices,
        payments,
        expenses,
        collections,
        dashboard,
        ai,
        reconciliation,
        reports,
        administration,
    ):
        api.include_router(module.router)
    app.include_router(api)

    @app.get("/health", tags=["Health"])
    def health(db: DbSession) -> dict[str, str]:
        """Liveness plus a database round trip (503 when the database is down)."""
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": settings.database_type, "ai_mode": settings.ai_mode, "version": __version__}

    return app


app = create_app()
