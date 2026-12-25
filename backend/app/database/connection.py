"""Engine creation and SQL Server bootstrap helpers."""

from __future__ import annotations

import warnings
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SAWarning

from backend.app.core.config import Settings, get_settings


class DatabaseSetupError(RuntimeError):
    """Raised with an actionable message when the database cannot be used."""


def build_engine(settings: Settings) -> Engine:
    """Create the SQLAlchemy engine for the configured database."""
    if settings.database_type == "sqlite":
        # Amounts are quantised to 2 decimals before every write, so SQLite's
        # REAL storage round-trips them exactly; the generic warning is noise.
        warnings.filterwarnings("ignore", message=".*does \\*not\\* support Decimal.*", category=SAWarning)
        settings.sqlite_file.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(settings.database_url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

        return engine
    return create_engine(settings.database_url, pool_pre_ping=True, pool_recycle=1800, connect_args={"timeout": 10})


@lru_cache
def get_engine() -> Engine:
    """Process-wide engine."""
    return build_engine(get_settings())


def installed_sql_server_drivers() -> list[str]:
    """ODBC drivers for SQL Server visible to this (64-bit) Python."""
    import pyodbc  # imported lazily so SQLite mode works without unixODBC

    return [name for name in pyodbc.drivers() if "SQL Server" in name]


def explain_database_error(settings: Settings, exc: Exception) -> str:
    """Turn a driver error into guidance the user can act on (without credentials)."""
    detail = str(getattr(exc, "orig", exc))
    hints = []
    if "28000" in detail or "Login failed" in detail:
        hints.append("The login was rejected. Check that your account has access to SQL Server.")
    if "4060" in detail or "Cannot open database" in detail:
        hints.append("The database is missing or inaccessible. Run sql/create_database.sql in SSMS.")
    if "IM002" in detail:
        hints.append(f"Install the 64-bit '{settings.db_driver}', or correct DB_DRIVER in .env.")
    if "08001" in detail or "timeout" in detail.lower():
        hints.append(
            "The server was not reachable. Check that the SQL Server service is running "
            "(services.msc) and that DB_SERVER in .env is correct."
        )
    if "certificate" in detail.lower():
        hints.append("For local development only, set DB_TRUST_SERVER_CERTIFICATE=yes.")
    if not hints:
        hints.append("Run 'python scripts/check_environment.py' for diagnostics.")
    hints.append("To run without SQL Server, explicitly set DATABASE_TYPE=sqlite in .env.")
    return f"SQL Server error: {detail}\n  - " + "\n  - ".join(hints)


def ensure_mssql_database(settings: Settings) -> bool:
    """Create the configured database when it is missing. Never drops anything.

    Returns ``True`` when a new database was created.
    """
    drivers = installed_sql_server_drivers()
    if settings.db_driver not in drivers:
        raise DatabaseSetupError(f"ODBC driver '{settings.db_driver}' was not found. Installed: {drivers or 'none'}.")
    # CREATE DATABASE is not allowed inside a transaction, hence AUTOCOMMIT.
    engine = create_engine(settings.mssql_url("master"), isolation_level="AUTOCOMMIT", connect_args={"timeout": 10})
    try:
        with engine.connect() as conn:
            if conn.scalar(text("SELECT DB_ID(:name)"), {"name": settings.db_name}) is not None:
                return False
            if not conn.scalar(text("SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'CREATE ANY DATABASE')")):
                raise DatabaseSetupError(
                    f"Database '{settings.db_name}' does not exist and this login may not create it. "
                    "Ask an administrator to run sql/create_database.sql in SSMS."
                )
            # DB_NAME is restricted to [A-Za-z0-9_] by Settings, so quoting is safe.
            conn.execute(text(f"CREATE DATABASE [{settings.db_name}]"))
            return True
    except (OperationalError, InterfaceError, DBAPIError) as exc:
        raise DatabaseSetupError(explain_database_error(settings, exc)) from exc
    finally:
        engine.dispose()


def verify_connection(settings: Settings, engine: Engine | None = None) -> str:
    """Run a trivial query and return a short description of the server."""
    engine = engine or get_engine()
    try:
        with engine.connect() as conn:
            if settings.database_type == "mssql":
                row = conn.execute(
                    text(
                        "SELECT DB_NAME(), CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(50)), "
                        "CAST(SERVERPROPERTY('Edition') AS nvarchar(100))"
                    )
                ).one()
                return f"SQL Server {row[1]} ({row[2]}), database '{row[0]}'"
            return f"SQLite {conn.scalar(text('SELECT sqlite_version()'))}"
    except DBAPIError as exc:
        if settings.database_type == "mssql":
            raise DatabaseSetupError(explain_database_error(settings, exc)) from exc
        raise DatabaseSetupError(f"SQLite error: {exc.orig}") from exc
