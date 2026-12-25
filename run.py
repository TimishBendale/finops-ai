"""Start FinOps AI with one command: python run.py

Validates the environment, prepares the database, then runs the FastAPI backend
and the Streamlit frontend until Ctrl+C.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HEALTH_TIMEOUT = 90


def step(message: str) -> None:
    """Print a progress line immediately."""
    print(f"  {message}", flush=True)


def fail(message: str) -> None:
    """Abort with an actionable message."""
    print(f"\nERROR: {message}\n", file=sys.stderr, flush=True)
    raise SystemExit(1)


def check_python() -> None:
    """Require 64-bit Python 3.11 to 3.13."""
    if not (3, 11) <= sys.version_info[:2] <= (3, 13):
        fail(f"Python 3.11, 3.12 or 3.13 is required; this is {sys.version.split()[0]}.")
    if struct.calcsize("P") != 8:
        fail("A 64-bit Python is required (the 64-bit ODBC driver cannot load into 32-bit Python).")
    step(f"Python {sys.version.split()[0]} (64-bit)")
    if sys.prefix == sys.base_prefix:
        step("Note: no virtual environment is active.")


def port_is_free(port: int) -> bool:
    """Whether nothing listens on the port and it can be bound."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def choose_port(preferred: int, label: str, taken: set[int]) -> int:
    """Return the preferred port or the next free one."""
    for port in range(preferred, preferred + 20):
        if port not in taken and port_is_free(port):
            if port != preferred:
                step(f"Port {preferred} is in use; the {label} will use {port} instead.")
            return port
    fail(f"No free port between {preferred} and {preferred + 19} for the {label}. Change {label.upper()}_PORT in .env.")
    raise AssertionError  # unreachable; keeps type checkers happy


def start(arguments: list[str], environment: dict[str, str]) -> subprocess.Popen:
    """Start a child with this interpreter, in its own group so shutdown is orderly."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    return subprocess.Popen(  # noqa: S603 - fixed arguments, no shell
        [sys.executable, "-m", *arguments],
        cwd=ROOT,
        env=environment,
        creationflags=flags,
        start_new_session=os.name != "nt",
    )


def wait_until_ready(url: str, process: subprocess.Popen, name: str) -> None:
    """Poll a health URL until it answers 200."""
    deadline = time.monotonic() + HEALTH_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            fail(f"The {name} stopped during startup (exit code {process.returncode}). See the log above.")
        try:
            with urllib.request.urlopen(url, timeout=3) as response:  # noqa: S310 - fixed http URL
                response.read()
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(0.5)
    fail(f"The {name} did not become ready within {HEALTH_TIMEOUT} seconds.")


def stop(processes: list[subprocess.Popen]) -> None:
    """Ask children to exit, then make sure they are gone."""
    for process in processes:
        if process.poll() is None:
            try:
                process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
            except OSError:
                process.terminate()
    deadline = time.monotonic() + 8
    for process in processes:
        try:
            process.wait(timeout=max(deadline - time.monotonic(), 0.1))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def prepare(with_seed: bool):
    """Load configuration and initialise the database."""
    try:
        from backend.app.core.env_file import ensure_env_file
    except ModuleNotFoundError as exc:
        fail(f"Package '{exc.name}' is missing. Run: python -m pip install -r requirements.txt")
    generated = ensure_env_file()
    if generated:
        step(f"Generated in .env: {', '.join(generated)}")
    from pydantic import ValidationError

    from backend.app.core.config import get_settings

    try:
        settings = get_settings()
        settings.require_jwt_secret()
    except ValidationError as exc:
        problems = "\n".join(f"  - {'.'.join(map(str, e['loc'])).upper()}: {e['msg']}" for e in exc.errors())
        fail(f"Invalid configuration in .env:\n{problems}")
    except RuntimeError as exc:
        fail(str(exc))
    step(f"Configuration: database={settings.database_type}, AI mode={settings.ai_mode}")
    if settings.ai_mode == "llm" and not settings.llm_api_key:
        step(
            f"Warning: LLM mode is on but no {settings.llm_provider} API key is set; "
            "answers will come from the rule-based engine."
        )

    from backend.app.database.connection import DatabaseSetupError
    from scripts.init_db import initialize

    try:
        initialize(settings, generated, with_seed=with_seed, log=step)
    except DatabaseSetupError as exc:
        fail(str(exc))
    return settings


def main() -> int:
    """Run the application until interrupted."""
    parser = argparse.ArgumentParser(description="Start FinOps AI")
    parser.add_argument("--check", action="store_true", help="prepare and verify everything, then exit")
    parser.add_argument("--no-seed", action="store_true", help="do not create demo data")
    arguments = parser.parse_args()

    print("\nFinOps AI - Intelligent Financial Operations Platform\n", flush=True)
    check_python()
    settings = prepare(with_seed=not arguments.no_seed)
    if arguments.check:
        print("\nAll checks passed. Run 'python run.py' to start.\n")
        return 0

    backend_port = choose_port(settings.backend_port, "backend", set())
    frontend_port = choose_port(settings.frontend_port, "frontend", {backend_port})
    environment = os.environ | {
        "BACKEND_PORT": str(backend_port),
        "FRONTEND_PORT": str(frontend_port),
        "API_BASE_URL": f"http://127.0.0.1:{backend_port}",
        "PYTHONUTF8": "1",
    }

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    if os.name == "nt":
        signal.signal(signal.SIGBREAK, interrupt)

    processes: list[subprocess.Popen] = []
    try:
        step("Starting the backend ...")
        backend = start(
            [
                "uvicorn",
                "backend.app.main:app",
                "--host",
                settings.backend_host,
                "--port",
                str(backend_port),
                "--no-access-log",
            ],
            environment,
        )
        processes.append(backend)
        wait_until_ready(f"http://127.0.0.1:{backend_port}/health", backend, "backend")
        step("Starting the frontend ...")
        frontend = start(
            ["streamlit", "run", "frontend/app.py", "--server.port", str(frontend_port), "--server.headless", "true"],
            environment,
        )
        processes.append(frontend)
        wait_until_ready(f"http://localhost:{frontend_port}/_stcore/health", frontend, "frontend")
        print(
            f"""
  FinOps AI is running
  --------------------------------------------------
  Application   http://localhost:{frontend_port}
  API           http://localhost:{backend_port}
  API docs      http://localhost:{backend_port}/docs
  Health check  http://localhost:{backend_port}/health
  --------------------------------------------------
  Demo accounts: python scripts/show_demo_accounts.py
  Press Ctrl+C to stop.
""",
            flush=True,
        )
        while True:
            for process, name in ((backend, "backend"), (frontend, "frontend")):
                if process.poll() is not None:
                    print(f"\nThe {name} stopped unexpectedly (exit code {process.returncode}).", file=sys.stderr)
                    return 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping ...", flush=True)
        return 0
    finally:
        # A second Ctrl+C must not interrupt the clean-up.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        stop(processes)
        if processes:
            print("Stopped.", flush=True)


if __name__ == "__main__":
    sys.exit(main())
