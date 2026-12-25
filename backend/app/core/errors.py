"""Domain exceptions, translated to HTTP responses in one place (``main.py``)."""

from __future__ import annotations


class AppError(Exception):
    """Base class for expected, user-presentable errors."""

    status_code = 400
    code = "bad_request"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AuthenticationError(AppError):
    """Credentials or token are missing, wrong or expired."""

    status_code = 401
    code = "unauthenticated"


class PermissionDenied(AppError):
    """The authenticated user lacks a required permission."""

    status_code = 403
    code = "forbidden"


class NotFoundError(AppError):
    """The record does not exist *in the caller's organization*."""

    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    """The request conflicts with current state (duplicates, wrong status)."""

    status_code = 409
    code = "conflict"


class BusinessRuleError(AppError):
    """The request is well-formed but violates a business rule."""

    status_code = 422
    code = "business_rule"


class PayloadTooLarge(AppError):
    """An upload exceeded the size limit."""

    status_code = 413
    code = "payload_too_large"
