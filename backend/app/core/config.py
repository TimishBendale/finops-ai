"""Centralised, environment-driven configuration."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """Application settings, read from environment variables and then ``.env``."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Database
    database_type: Literal["mssql", "sqlite"] = "sqlite"
    db_server: str = "localhost"
    db_name: str = Field(default="FinOpsAI", pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    db_driver: str = "ODBC Driver 17 for SQL Server"
    db_trusted_connection: bool = True
    db_username: str = ""
    db_password: str = ""
    db_encrypt: bool = True
    db_trust_server_certificate: bool = False
    sqlite_path: str = "data/finops_demo.db"

    # Servers
    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    frontend_port: int = 8501
    api_base_url: str = "http://127.0.0.1:8000"
    cors_origins: str = ""

    # AI
    ai_mode: Literal["demo", "llm"] = "demo"
    llm_provider: Literal["gemini", "openai"] = "gemini"
    gemini_api_key: str = ""
    openai_api_key: str = ""
    gemini_model: str = "gemini-flash-latest"
    openai_model: str = "gpt-5.6-terra"
    llm_timeout_seconds: int = 45
    ai_max_steps: int = Field(default=24, ge=4, le=100)

    # Security
    jwt_secret_key: str = ""
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    access_token_expire_minutes: int = Field(default=60, ge=1, le=1440)
    resume_session_hours: int = Field(default=8, ge=0, le=168)
    bcrypt_rounds: int = Field(default=12, ge=4, le=16)
    max_upload_bytes: int = 2 * 1024 * 1024

    # Demo data (development only)
    seed_demo_data: bool = True
    demo_admin_password: str = ""
    demo_accountant_password: str = ""
    demo_viewer_password: str = ""

    @model_validator(mode="after")
    def _guard_production(self) -> Settings:
        if self.app_env == "production":
            if self.db_trust_server_certificate:
                raise ValueError("DB_TRUST_SERVER_CERTIFICATE must be 'no' in production.")
            if self.seed_demo_data:
                self.seed_demo_data = False
        return self

    @property
    def odbc_connection_string(self) -> str:
        """Raw ODBC string for the configured SQL Server database."""
        return self.odbc_string_for(self.db_name)

    def odbc_string_for(self, database: str) -> str:
        """Build an ODBC connection string for ``database``."""

        def yes_no(flag: bool) -> str:
            return "yes" if flag else "no"

        def quote(value: str) -> str:
            # ODBC quoting: wrap in braces and double any closing brace.
            return "{" + value.replace("}", "}}") + "}"

        parts = [
            f"DRIVER={quote(self.db_driver)}",
            f"SERVER={self.db_server}",
            f"DATABASE={database}",
        ]
        if self.db_trusted_connection:
            parts.append("Trusted_Connection=yes")
        else:
            parts += [f"UID={quote(self.db_username)}", f"PWD={quote(self.db_password)}"]
        parts += [
            f"Encrypt={yes_no(self.db_encrypt)}",
            f"TrustServerCertificate={yes_no(self.db_trust_server_certificate)}",
        ]
        return ";".join(parts) + ";"

    @property
    def sqlite_file(self) -> Path:
        """Absolute path of the SQLite demonstration database."""
        path = Path(self.sqlite_path)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def database_url(self) -> URL:
        """SQLAlchemy URL for the configured database."""
        if self.database_type == "mssql":
            return self.mssql_url(self.db_name)
        return URL.create("sqlite+pysqlite", database=str(self.sqlite_file))

    def mssql_url(self, database: str) -> URL:
        """SQLAlchemy URL for a named SQL Server database."""
        return URL.create("mssql+pyodbc", query={"odbc_connect": self.odbc_string_for(database)})

    @property
    def allowed_origins(self) -> list[str]:
        """Explicit CORS allow-list; never a wildcard."""
        if self.cors_origins.strip():
            return [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return [f"http://localhost:{self.frontend_port}", f"http://127.0.0.1:{self.frontend_port}"]

    @property
    def llm_api_key(self) -> str:
        """API key of the active provider (may be empty)."""
        return self.gemini_api_key if self.llm_provider == "gemini" else self.openai_api_key

    @property
    def llm_model(self) -> str:
        """Model name of the active provider."""
        return self.gemini_model if self.llm_provider == "gemini" else self.openai_model

    def require_jwt_secret(self) -> str:
        """Return the signing secret, failing loudly when it is missing or weak."""
        if len(self.jwt_secret_key) < 32:
            raise RuntimeError(
                "JWT_SECRET_KEY is missing or shorter than 32 characters. "
                "Run 'python run.py' (development) to generate one, or set it in the environment."
            )
        return self.jwt_secret_key


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()
