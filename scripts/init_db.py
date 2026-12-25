"""Create the database when missing, apply migrations and seed demo data.

Usage: python scripts/init_db.py [--no-seed]
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import Settings, get_settings
from backend.app.core.env_file import DEMO_PASSWORD_KEYS, ensure_env_file
from backend.app.database.connection import (
    DatabaseSetupError,
    ensure_mssql_database,
    verify_connection,
)
from backend.app.database.migrate import upgrade_to_head
from backend.app.database.session import new_session


def initialize(settings: Settings, generated: list[str], with_seed: bool = True, log: Callable = print) -> None:
    """Bring the configured database to a usable state. Never drops data."""
    if settings.database_type == "mssql":
        if ensure_mssql_database(settings):
            log(f"Created database '{settings.db_name}'.")
        else:
            log(f"Database '{settings.db_name}' already exists; it is left as is.")
    log(f"Connected: {verify_connection(settings)}")
    upgrade_to_head()
    log("Migrations are up to date.")
    if not (with_seed and settings.seed_demo_data and settings.app_env == "development"):
        return
    from scripts.seed_data import seed, sync_demo_passwords

    with new_session() as db:
        if seed(db, settings):
            log("Synthetic demo data created.")
        else:
            log("Demo data already present; nothing was duplicated.")
            if set(generated) & set(DEMO_PASSWORD_KEYS):
                sync_demo_passwords(db, settings)
                log("New demo passwords from .env were applied.")


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-seed", action="store_true", help="skip demo data")
    arguments = parser.parse_args()
    generated = ensure_env_file()
    try:
        initialize(get_settings(), generated, with_seed=not arguments.no_seed)
    except DatabaseSetupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
