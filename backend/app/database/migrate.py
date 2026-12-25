"""Programmatic Alembic access used by run.py, scripts and tests."""

from __future__ import annotations

from alembic import command
from alembic.config import Config

from backend.app.core.config import PROJECT_ROOT


def upgrade_to_head() -> None:
    """Apply all pending migrations to the configured database."""
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    command.upgrade(config, "head")
