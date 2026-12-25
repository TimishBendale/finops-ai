"""Creates and completes the local, Git-ignored ``.env`` file."""

from __future__ import annotations

import secrets
import shutil
from pathlib import Path

from dotenv import dotenv_values

from backend.app.core.config import ENV_FILE, PROJECT_ROOT

DEMO_PASSWORD_KEYS = (
    "DEMO_ADMIN_PASSWORD",
    "DEMO_ACCOUNTANT_PASSWORD",
    "DEMO_VIEWER_PASSWORD",
)


def _set_value(text: str, key: str, value: str) -> str:
    """Replace ``KEY=...`` in ``text`` or append it when absent."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[index] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def ensure_env_file(path: Path = ENV_FILE) -> list[str]:
    """Ensure ``.env`` exists and holds generated secrets.

    Existing non-empty values are never changed. Returns the names (not values)
    of the keys that were generated.
    """
    if not path.exists():
        shutil.copyfile(PROJECT_ROOT / ".env.example", path)
    text = path.read_text(encoding="utf-8")
    current = dotenv_values(path)
    if (current.get("APP_ENV") or "development") == "production":
        return []

    generated: list[str] = []
    if not current.get("JWT_SECRET_KEY"):
        text = _set_value(text, "JWT_SECRET_KEY", secrets.token_urlsafe(48))
        generated.append("JWT_SECRET_KEY")
    for key in DEMO_PASSWORD_KEYS:
        if not current.get(key):
            # The suffix guarantees the password policy (upper, lower, digit) is met.
            text = _set_value(text, key, secrets.token_urlsafe(12) + "aA7")
            generated.append(key)
    if generated:
        path.write_text(text, encoding="utf-8")
    return generated
