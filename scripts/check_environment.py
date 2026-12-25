"""Print a diagnosis of the local environment. Reveals no secrets."""

from __future__ import annotations

import importlib.metadata
import platform
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    """Run all checks and return a process exit code."""
    healthy = True

    def report(ok: bool, label: str, detail: str) -> None:
        nonlocal healthy
        healthy &= ok
        print(f"[{'OK' if ok else 'FAIL'}] {label}: {detail}")

    report((3, 11) <= sys.version_info[:2] <= (3, 13), "Python", platform.python_version())
    report(struct.calcsize("P") == 8, "Architecture", f"{struct.calcsize('P') * 8}-bit")
    report(sys.prefix != sys.base_prefix, "Virtual environment", sys.prefix)
    missing = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if "==" in line and not line.startswith("#"):
            name, wanted = line.strip().split("==")
            try:
                if importlib.metadata.version(name) != wanted:
                    missing.append(f"{name} (want {wanted})")
            except importlib.metadata.PackageNotFoundError:
                missing.append(name)
    report(not missing, "Packages", ", ".join(missing) or "all pinned versions installed")
    if missing:
        return 1

    from backend.app.core.config import get_settings
    from backend.app.database.connection import installed_sql_server_drivers

    settings = get_settings()
    report((ROOT / ".env").exists(), ".env", "present" if (ROOT / ".env").exists() else "run python run.py")
    report(len(settings.jwt_secret_key) >= 32, "JWT secret", "configured" if settings.jwt_secret_key else "missing")
    print(f"[INFO] Database type: {settings.database_type}   AI mode: {settings.ai_mode}")
    if settings.database_type == "mssql":
        drivers = installed_sql_server_drivers()
        report(settings.db_driver in drivers, "ODBC driver", f"{settings.db_driver}; installed: {drivers}")
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
