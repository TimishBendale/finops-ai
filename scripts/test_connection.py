"""Test the configured database connection without changing anything."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import get_settings
from backend.app.database.connection import DatabaseSetupError, verify_connection


def main() -> int:
    """Return 0 when the database answers."""
    try:
        print(f"Connected: {verify_connection(get_settings())}")
    except DatabaseSetupError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
