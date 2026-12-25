"""Password hashing and JWT handling."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt

from backend.app.core.config import Settings
from backend.app.core.errors import AuthenticationError

MAX_PASSWORD_BYTES = 72  # bcrypt ignores/rejects anything longer


def hash_password(password: str, rounds: int = 12) -> str:
    """Hash a password with bcrypt and a random salt."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds)).decode("ascii")


def verify_password(password: str, hashed: str) -> bool:
    """Check a password in constant time; malformed input simply fails."""
    raw = password.encode("utf-8")
    if len(raw) > MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, hashed.encode("ascii"))
    except ValueError:
        return False


def password_problems(password: str) -> list[str]:
    """Return human-readable password policy violations (empty when acceptable)."""
    problems = []
    if len(password) < 10:
        problems.append("be at least 10 characters")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        problems.append("be at most 72 bytes")
    if not any(c.islower() for c in password):
        problems.append("contain a lowercase letter")
    if not any(c.isupper() for c in password):
        problems.append("contain an uppercase letter")
    if not any(c.isdigit() for c in password):
        problems.append("contain a digit")
    return problems


@dataclass(frozen=True)
class TokenClaims:
    """Validated contents of an access token."""

    user_id: int
    jti: str


def create_access_token(
    settings: Settings, user_id: int, expires_in: timedelta | None = None, jti: str | None = None
) -> tuple[str, str, datetime]:
    """Create a signed JWT. Returns ``(token, jti, expiry)`` with a naive-UTC expiry."""
    now = datetime.now(UTC)
    expires = now + (expires_in or timedelta(minutes=settings.access_token_expire_minutes))
    jti = jti or uuid.uuid4().hex
    token = jwt.encode(
        {"sub": str(user_id), "jti": jti, "iat": now, "exp": expires, "type": "access"},
        settings.require_jwt_secret(),
        algorithm=settings.jwt_algorithm,
    )
    return token, jti, expires.replace(tzinfo=None)


def decode_access_token(settings: Settings, token: str) -> TokenClaims:
    """Verify signature, expiry and shape of a JWT."""
    try:
        payload = jwt.decode(
            token,
            settings.require_jwt_secret(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub", "jti"]},
        )
        if payload.get("type") != "access":
            raise AuthenticationError("Invalid authentication token.")
        return TokenClaims(user_id=int(payload["sub"]), jti=payload["jti"])
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Your session has expired. Please sign in again.") from exc
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise AuthenticationError("Invalid authentication token.") from exc
