"""Print the development-only demo accounts stored in your local .env."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import get_settings
from scripts.seed_data import DEMO_USERS


def main() -> int:
    """List email, role and password."""
    settings = get_settings()
    if settings.app_env != "development":
        print("Demo accounts exist only when APP_ENV=development.", file=sys.stderr)
        return 1
    for email, _, role, key in DEMO_USERS:
        print(f"{role.value:<11} {email:<30} {getattr(settings, key) or '(run python run.py first)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
