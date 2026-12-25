"""Configuration, security, logging and bootstrap helpers."""

import logging
from datetime import timedelta
from unittest.mock import patch

import jwt
import pytest
from pydantic import ValidationError

from backend.app.core import env_file
from backend.app.core.config import Settings, get_settings
from backend.app.core.errors import AuthenticationError
from backend.app.core.logging_config import JsonFormatter, redact
from backend.app.core.permissions import Permission, Role, has_permission
from backend.app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    password_problems,
    verify_password,
)
from backend.app.database import connection


def settings(**values) -> Settings:
    """Settings independent of the developer's .env file."""
    return Settings(_env_file=None, **values)


class TestConfiguration:
    def test_mssql_connection_string(self):
        s = settings(database_type="mssql", db_server="HOST", db_name="Books", db_trust_server_certificate=True)
        assert s.odbc_connection_string == (
            "DRIVER={ODBC Driver 17 for SQL Server};SERVER=HOST;DATABASE=Books;Trusted_Connection=yes;"
            "Encrypt=yes;TrustServerCertificate=yes;"
        )
        assert s.database_url.drivername == "mssql+pyodbc"
        assert s.database_url.query["odbc_connect"] == s.odbc_connection_string

    def test_sql_login_credentials_cannot_inject_options(self):
        s = settings(db_trusted_connection=False, db_username="app", db_password="a};SERVER=evil")
        assert "PWD={a}};SERVER=evil};" in s.odbc_connection_string

    def test_database_name_is_restricted(self):
        with pytest.raises(ValidationError):
            settings(db_name="x]; DROP DATABASE master")

    def test_production_guards(self):
        with pytest.raises(ValidationError, match="TRUST"):
            settings(app_env="production", db_trust_server_certificate=True)
        assert (
            settings(app_env="production", db_trust_server_certificate=False, seed_demo_data=True).seed_demo_data
            is False
        )

    def test_weak_secret_is_rejected(self):
        with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
            settings(jwt_secret_key="short").require_jwt_secret()

    def test_cors_never_uses_a_wildcard(self):
        assert "*" not in settings().allowed_origins
        assert settings(cors_origins="https://a.example, https://b.example").allowed_origins == [
            "https://a.example",
            "https://b.example",
        ]


class TestEnvFile:
    def test_generates_secrets_once(self, tmp_path):
        path = tmp_path / ".env"
        generated = env_file.ensure_env_file(path)
        assert "JWT_SECRET_KEY" in generated and "DEMO_ADMIN_PASSWORD" in generated
        before = path.read_text(encoding="utf-8")
        assert env_file.ensure_env_file(path) == []
        assert path.read_text(encoding="utf-8") == before

    def test_production_file_is_untouched(self, tmp_path):
        path = tmp_path / ".env"
        path.write_text("APP_ENV=production\n", encoding="utf-8")
        assert env_file.ensure_env_file(path) == []

    def test_generated_demo_passwords_meet_the_policy(self, tmp_path):
        path = tmp_path / ".env"
        env_file.ensure_env_file(path)
        values = env_file.dotenv_values(path)
        assert all(password_problems(values[k]) == [] for k in env_file.DEMO_PASSWORD_KEYS)


class TestPasswords:
    def test_hash_is_salted_and_verifiable(self):
        first, second = hash_password("Secret-123456", 4), hash_password("Secret-123456", 4)
        assert first != second
        assert verify_password("Secret-123456", first)
        assert not verify_password("wrong", first)

    def test_malformed_input_fails_safely(self):
        assert not verify_password("x", "not-a-hash")
        assert not verify_password("x" * 100, hash_password("x", 4))

    def test_policy(self):
        assert password_problems("Good-Pass-1234") == []
        assert len(password_problems("short")) == 3


class TestTokens:
    def test_round_trip(self):
        token, jti, _ = create_access_token(get_settings(), 7)
        claims = decode_access_token(get_settings(), token)
        assert (claims.user_id, claims.jti) == (7, jti)

    def test_expired(self):
        token, _, _ = create_access_token(get_settings(), 7, timedelta(seconds=-5))
        with pytest.raises(AuthenticationError, match="expired"):
            decode_access_token(get_settings(), token)

    @pytest.mark.parametrize("key", ["y" * 40, None])
    def test_forged_tokens_are_rejected(self, key):
        payload = {"sub": "1", "jti": "a", "exp": 9_999_999_999, "type": "access"}
        token = jwt.encode(payload, key or "", algorithm="HS256" if key else "none")
        with pytest.raises(AuthenticationError):
            decode_access_token(get_settings(), token)


def test_role_matrix():
    assert all(has_permission(Role.ADMIN, p) for p in Permission)
    assert not has_permission(Role.ACCOUNTANT, Permission.RECONCILIATION_APPROVE)
    assert not has_permission(Role.ACCOUNTANT, Permission.USER_MANAGE)
    writes = [p for p in Permission if p.value.endswith((":write", ":manage", ":approve", ":void", ":propose"))]
    assert not any(has_permission(Role.VIEWER, p) for p in writes)


def test_logs_are_redacted():
    text = redact("Bearer abc.def.ghi password=hunter2 api_key: 'k123' jane.doe@example.com sk-abcdefghijklmnopqrst")
    for secret in ("abc.def", "hunter2", "k123", "jane.doe", "sk-abc"):
        assert secret not in text
    record = logging.LogRecord("x", logging.INFO, "", 0, "token=%s", ("s3cret",), None)
    assert "s3cret" not in JsonFormatter().format(record)


class TestDatabaseBootstrap:
    def test_missing_driver_is_actionable(self):
        with (
            patch.object(connection, "installed_sql_server_drivers", return_value=["SQL Server"]),
            pytest.raises(connection.DatabaseSetupError, match="was not found"),
        ):
            connection.ensure_mssql_database(settings(database_type="mssql"))

    @pytest.mark.parametrize(
        ("detail", "hint"),
        [
            ("28000 Login failed", "login was rejected"),
            ("IM002", "Install the 64-bit"),
            ("08001 timeout", "service is running"),
            ("4060", "create_database.sql"),
            ("other", "check_environment.py"),
        ],
    )
    def test_errors_explain_the_fix_without_switching_databases(self, detail, hint):
        message = connection.explain_database_error(settings(), Exception(detail))
        assert hint in message
        assert "explicitly set DATABASE_TYPE=sqlite" in message
