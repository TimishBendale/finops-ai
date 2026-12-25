"""Browser tests: real backend, real frontend and Chromium, on a throwaway SQLite database.

Run them with ``python scripts/run_tests.py --e2e``. They never read or write the
database configured in .env.
"""

from __future__ import annotations

import os
import re
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
playwright = pytest.importorskip("playwright.sync_api", reason="install requirements-dev.txt to run browser tests")
WAIT = 20_000


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for(url: str, process: subprocess.Popen, log: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            with urllib.request.urlopen(url, timeout=2):  # noqa: S310 - fixed local address
                return
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    raise RuntimeError(f"{url} did not start.\n{log.read_text(encoding='utf-8', errors='replace')[-2000:]}")


@dataclass
class Server:
    """The running application and how to reach it."""

    url: str
    api: str
    passwords: dict[str, str]
    start: Callable[[], None]
    stop: Callable[[], None]
    stop_backend: Callable[[], None]
    tokens: dict[str, str] = field(default_factory=dict)

    def request(self, method: str, path: str, role: str = "admin", **options) -> httpx.Response:
        """Direct API call, used to prepare data and to verify what the page showed."""
        if role not in self.tokens:
            body = {"email": f"{role}@demo.example.com", "password": self.passwords[role]}
            answer = httpx.post(f"{self.api}/api/v1/auth/login", json=body, timeout=30)
            answer.raise_for_status()
            self.tokens[role] = answer.json()["access_token"]
        headers = {"Authorization": f"Bearer {self.tokens[role]}"} | options.pop("headers", {})
        return httpx.request(method, f"{self.api}/api/v1{path}", headers=headers, timeout=60, **options)

    def customer(self, name: str, **values) -> dict:
        """Create a synthetic customer."""
        email = f"{uuid_name(name)}@example.com"
        body = {"company_name": name, "customer_name": "Test Contact", "email": email} | values
        answer = self.request("POST", "/customers", json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()

    def invoice(self, customer: dict, amount: str, issued: str, due: str) -> dict:
        """Create an issued invoice with one line."""
        items = [{"description": "Service", "quantity": "1", "unit_price": amount}]
        body = {"customer_id": customer["id"], "issue_date": issued, "due_date": due, "items": items}
        answer = self.request("POST", "/invoices", json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()


def uuid_name(name: str) -> str:
    """Unique, readable local part for an email address."""
    return f"{re.sub('[^a-z0-9]+', '-', name.lower()).strip('-')}-{secrets.token_hex(3)}"


@pytest.fixture(scope="session")
def server(tmp_path_factory) -> Iterator[Server]:
    """Start both services on free ports with demo data in a temporary database."""
    folder = tmp_path_factory.mktemp("e2e")
    passwords = {role: f"E2e-{secrets.token_hex(6)}A1" for role in ("admin", "accountant", "viewer")}
    backend_port, frontend_port = _free_port(), _free_port()
    api = f"http://127.0.0.1:{backend_port}"
    environment = os.environ | {
        "APP_ENV": "test",
        "DATABASE_TYPE": "sqlite",
        "SQLITE_PATH": str(folder / "e2e.db"),
        "JWT_SECRET_KEY": secrets.token_urlsafe(48),
        "BCRYPT_ROUNDS": "4",
        "AI_MODE": "demo",
        "GEMINI_API_KEY": "",
        "OPENAI_API_KEY": "",
        "API_BASE_URL": api,
        "PYTHONUTF8": "1",
        **{f"DEMO_{role.upper()}_PASSWORD": value for role, value in passwords.items()},
    }
    prepare = (
        "from backend.app.database.migrate import upgrade_to_head as up;"
        "from backend.app.database.session import new_session as new;"
        "from backend.app.core.config import get_settings as s;"
        "from scripts.seed_data import seed;"
        "up(); db = new(); seed(db, s()); db.close()"
    )
    subprocess.run([sys.executable, "-c", prepare], cwd=ROOT, env=environment, check=True, timeout=120)  # noqa: S603
    running: list[subprocess.Popen] = []
    logs = [folder / "backend.log", folder / "frontend.log"]
    commands = (
        ["uvicorn", "backend.app.main:app", "--port", str(backend_port), "--log-level", "warning"],
        ["streamlit", "run", "frontend/app.py", "--server.port", str(frontend_port), "--server.headless", "true"],
    )

    def start() -> None:
        for command, log in zip(commands, logs, strict=True):
            with log.open("ab") as output:
                running.append(
                    subprocess.Popen(  # noqa: S603
                        [sys.executable, "-m", *command], cwd=ROOT, env=environment, stdout=output, stderr=output
                    )
                )
        _wait_for(f"{api}/health", running[0], logs[0])
        _wait_for(f"http://127.0.0.1:{frontend_port}/_stcore/health", running[1], logs[1])

    def stop() -> None:
        for process in running:
            process.terminate()
            process.wait(timeout=15)
        running.clear()

    def stop_backend() -> None:
        running[0].terminate()
        running[0].wait(timeout=15)

    start()
    yield Server(f"http://localhost:{frontend_port}", api, passwords, start, stop, stop_backend)
    stop()


@pytest.fixture(scope="session")
def browser() -> Iterator:
    """Playwright's Chromium, or an installed Chrome or Edge."""
    with playwright.sync_playwright() as driver:
        for options in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
            try:
                instance = driver.chromium.launch(**options)
                break
            except playwright.Error:
                continue
        else:
            pytest.fail("No browser found. Run: python -m playwright install chromium")
        yield instance
        instance.close()


class App:
    """What a person does in the interface."""

    def __init__(self, server: Server, page) -> None:
        self.server, self.page = server, page
        self.dialog = page.get_by_role("dialog")
        self.main = page.get_by_test_id("stMain")

    def settle(self) -> None:
        """Wait until Streamlit has finished drawing."""
        self.page.wait_for_timeout(150)
        self.page.wait_for_function(
            """() => !document.querySelector('[data-testid="stStatusWidget"], [data-testid="stSpinner"]')
                  && !document.querySelector('[data-stale="true"]')""",
            timeout=60_000,
        )
        self.page.wait_for_timeout(150)

    def open(self) -> App:
        self.page.goto(self.server.url)
        self.page.get_by_label("Email", exact=True).wait_for()
        self.settle()
        return self

    def sign_in(self, email: str, password: str) -> App:
        self.page.get_by_label("Email", exact=True).fill(email)
        self.page.get_by_label("Password", exact=True).fill(password)
        self.page.get_by_role("button", name="Sign in", exact=True).click()
        self.settle()
        return self

    def login(self, role: str) -> App:
        self.open().sign_in(f"{role}@demo.example.com", self.server.passwords[role])
        self.page.get_by_role("heading", name="Dashboard").wait_for()
        self.settle()
        return self

    def navigation(self) -> list[str]:
        links = self.page.get_by_test_id("stSidebarNavLink").all_inner_texts()
        return [text.strip().splitlines()[-1] for text in links]

    def go(self, name: str) -> App:
        self.page.get_by_test_id("stSidebarNavLink").filter(has_text=name).click()
        self.page.get_by_role("heading", name=name, level=1).wait_for()
        self.settle()
        return self

    def button(self, name: str, scope=None, exact: bool = True) -> None:
        (scope or self.main).get_by_role("button", name=name, exact=exact).locator("visible=true").first.click()
        self.settle()

    def tab(self, name: str) -> None:
        self.page.get_by_role("tab", name=re.compile(name)).click()
        self.settle()

    def number(self, label: str, value: str, scope=None, key: str = "Enter") -> None:
        box = (scope or self.main).locator(f'input[aria-label="{label}"]').locator("visible=true").first
        box.fill(value)
        box.press(key)  # Enter would submit when the field belongs to a form
        self.settle()

    def text(self, label: str, value: str, scope=None) -> None:
        box = (scope or self.main).get_by_label(label, exact=True).locator("visible=true").first
        box.fill(value)
        box.press("Tab")
        self.settle()

    def choose(self, label: str, option: str, scope=None) -> None:
        box = (scope or self.main).get_by_role("combobox", name=re.compile(rf"\b{re.escape(label)}")).first
        box.click()
        box.fill(option)
        self.page.get_by_role("option").filter(has_text=option).first.click()
        self.settle()

    def select_row(self, table: int = 0, row: int = 0) -> None:
        """Tick a row of a selectable table (drawn on a canvas)."""
        box = self.main.get_by_test_id("stDataFrame").locator("visible=true").nth(table).bounding_box()
        self.page.mouse.click(box["x"] + 16, box["y"] + 52 + 35 * row)
        self.settle()

    def toast(self, text: str) -> None:
        self.page.get_by_test_id("stToast").filter(has_text=text).first.wait_for()
        self.settle()

    def sees(self, text: str | re.Pattern) -> None:
        self.page.get_by_text(text).locator("visible=true").first.wait_for()

    def content(self) -> str:
        return self.main.inner_text()

    def download(self, name: str) -> tuple[str, bytes]:
        with self.page.expect_download(timeout=60_000) as waiting:
            self.main.get_by_role("button", name=name, exact=True).locator("visible=true").first.click()
        return waiting.value.suggested_filename, Path(waiting.value.path()).read_bytes()

    def assert_healthy(self) -> None:
        """No traceback, no error box and no horizontal page overflow."""
        assert self.page.get_by_test_id("stException").count() == 0
        assert self.page.get_by_test_id("stAlertContentError").count() == 0
        assert self.page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 1


@pytest.fixture
def new_app(server, browser, request) -> Iterator[Callable[..., App]]:
    """Open independent browser sessions; a screenshot is kept when a test fails."""
    opened = []

    def create(width: int = 1440, height: int = 1000) -> App:
        context = browser.new_context(viewport={"width": width, "height": height}, accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(WAIT)
        opened.append((context, page))
        return App(server, page)

    yield create
    failed = getattr(request.node, "failed", False)
    folder = ROOT / "data" / "e2e_failures"
    for number, (context, page) in enumerate(opened):
        if failed:
            folder.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=folder / f"{request.node.name[:80]}-{number}.png".replace("/", "_"), full_page=True)
        context.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Remember failures so that the fixture can take a screenshot."""
    outcome = yield
    if call.when == "call" and outcome.get_result().failed:
        item.failed = True
