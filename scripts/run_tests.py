"""Run the test suites.

    python scripts/run_tests.py                 unit and integration tests (default)
    python scripts/run_tests.py --unit          calculations, rules and the agent graph
    python scripts/run_tests.py --integration   API, database and security tests
    python scripts/run_tests.py --e2e           browser tests (needs Chromium, Chrome or Edge)
    python scripts/run_tests.py --all           everything above
    python scripts/run_tests.py --coverage      add a combined coverage report
    python scripts/run_tests.py --mssql         use SQL Server (database FinOpsAI_Test) instead of SQLite

No option touches the development database: every part runs in its own temporary SQLite file, or
in the separate SQL Server test database, whose name must end in "_Test". Parts run side by side.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed)")

SUITES = {
    "unit": ["tests/unit", "tests/agents"],
    "integration": ["tests/integration"],
    "e2e": ["tests/e2e"],
}


def parts(suite: str, single: bool) -> list[list[str]]:
    """Split a suite into file groups that do not depend on each other."""
    if single:
        return [SUITES[suite]]
    if suite == "e2e":
        # Selections are complementary, so together they always cover the whole file.
        named = [
            "payment_lifecycle or sign_in or draft or typed or repeatedly",
            "reconciliation or what_if or backend or toolbar or declined",
            "every_page or registration or selection or inactive",
        ]
        rest = " and ".join(f"not ({selection})" for selection in named)
        return [[*SUITES["e2e"], "-k", selection] for selection in [*named, rest]]
    files = sorted(p for folder in SUITES[suite] for p in (ROOT / folder).glob("test_*.py"))
    files.sort(key=lambda p: p.stat().st_size, reverse=True)
    groups: list[list[Path]] = [[] for _ in range(1 if suite == "unit" else 4)]
    for path in files:
        min(groups, key=lambda g: sum(p.stat().st_size for p in g)).append(path)
    return [[str(p.relative_to(ROOT)) for p in group] for group in groups if group]


def run(name: str, arguments: list[str], env: dict[str, str], coverage_file: Path | None) -> dict:
    """Run one part and collect its counts."""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *arguments]
    if coverage_file:
        command += ["--cov=backend", "--cov-report="]
        env = env | {"COVERAGE_FILE": str(coverage_file)}
    started = time.perf_counter()
    result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        command, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    lines = result.stdout.strip().splitlines()
    counts = {word.rstrip("s") if word.startswith("error") else word: int(n) for n, word in COUNT.findall(lines[-1])}
    return {
        "name": name,
        "code": result.returncode,
        "counts": counts,
        "seconds": time.perf_counter() - started,
        "output": result.stdout + result.stderr,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for option in ("unit", "integration", "e2e", "all", "coverage", "mssql"):
        parser.add_argument(f"--{option}", action="store_true")
    options = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True, errors="replace")
    chosen = [s for s in SUITES if options.all or getattr(options, s)] or ["unit", "integration"]

    env = os.environ | {"PYTHONUTF8": "1"}
    env.pop("RUN_MSSQL_TESTS", None)
    jobs = []
    for suite in chosen:
        extra = {"RUN_E2E": "1"} if suite == "e2e" else {}
        if options.mssql and suite != "e2e":
            extra["RUN_MSSQL_TESTS"] = "1"
        for number, arguments in enumerate(parts(suite, options.mssql and suite != "e2e"), 1):
            jobs.append((f"{suite} {number}", arguments, env | extra))

    # SQL Server parts share one database, so they must not overlap.
    workers = 1 if options.mssql else min(4, os.cpu_count() or 1)
    with tempfile.TemporaryDirectory(prefix="finops-coverage-", ignore_cleanup_errors=True) as folder:
        files = [Path(folder) / f".coverage.{i}" if options.coverage else None for i in range(len(jobs))]
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(lambda job, file: run(*job, file), jobs, files))

        total: dict[str, int] = {}
        for item in results:
            for word, number in item["counts"].items():
                total[word] = total.get(word, 0) + number
            state = "ok" if item["code"] == 0 else "FAILED"
            detail = ", ".join(f"{n} {w}" for w, n in item["counts"].items())
            print(f"{item['name']:<15} {state:<7} {detail or 'no result'}  ({item['seconds']:.0f} s)")
            if item["code"]:
                print(item["output"])
        print("Total:", ", ".join(f"{n} {w}" for w, n in total.items()) or "no tests ran")

        if options.coverage:
            target = env | {"COVERAGE_FILE": str(Path(folder) / ".coverage")}
            for arguments in (["combine", "-q", folder], ["report", "--skip-covered"]):
                command = [sys.executable, "-m", "coverage", *arguments]
                subprocess.run(command, cwd=ROOT, env=target)  # noqa: S603 - fixed arguments, no shell
    return int(any(item["code"] for item in results) or not total.get("passed"))


if __name__ == "__main__":
    sys.exit(main())
