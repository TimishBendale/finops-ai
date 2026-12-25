# FinOps AI – Agentic Financial Operations Platform

![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776AB)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![LangGraph](https://img.shields.io/badge/Agents-LangGraph-1f4e9e)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B)
![SQL Server](https://img.shields.io/badge/Database-SQL%20Server%20%7C%20SQLite-14213d)
![License](https://img.shields.io/badge/License-MIT-green)

FinOps AI manages invoices, payments, expenses and bank reconciliation, and adds a team of
LangGraph agents that answer questions from the same records. It is written entirely in Python
and starts with one command. No API key is needed: a rule-based demo mode runs the same agent
workflow offline.

![Dashboard](docs/screenshots/dashboard.png)

## The problem and the approach

Small finance teams keep invoices, bank statements and expenses in separate tools. Matching them by
hand is slow, overdue money goes unnoticed, and a chatbot that guesses numbers is worse than none.

FinOps AI is built around three rules:

- **Code calculates, the model explains.** Every figure comes from tested Python and SQL. A language
  model may choose tools and word the answer, but it never runs SQL.
- **People approve money movements.** Agents can only propose reconciliations. An administrator
  approves them, and the backend re-checks permission and state at that moment.
- **Every organization is isolated.** Each query is filtered by the signed-in user's organization,
  including queries made by agents.

## Features

| Area | What it does |
|---|---|
| Dashboard | KPIs, cash flow, receivables by age, top customers, period comparison |
| Customers, invoices | Create, edit, search, export; drafts, partial payments, overdue status, PDF invoices with your payment instructions |
| Payments, expenses | Receipts, voids with a reason, expense approval, category analysis; a repeated request never saves an invoice, expense or payment twice |
| Currencies | Invoices and expenses in any currency, totals in one base currency, exchange gain and loss |
| Bank reconciliation | CSV import with preview, explained match scores, duplicate detection, approve or reject, books-against-bank check |
| AI assistant | Supervisor and five specialist agents; every answer shows its sources, calculation and agent activity |
| Forecast and what-if | 7, 30, 60 and 90 days with written assumptions; simulate late payers, higher costs or collected debts |
| Collections | Overdue invoices ranked by an explained score, payment behaviour per customer, reminder drafts |
| Health score | One figure from five weighted factors, each with its evidence and a suggestion |
| Approval Center | Every change proposed by an agent, with evidence and expected impact, for an administrator to decide; optionally a second person |
| Anomalies | Duplicate payments, unusual amounts and inconsistent records, using robust statistics |
| Reports | PDF, Excel and CSV |
| Security | Roles, revocable sessions, account lockout, audit log |

| Reconciliation | AI assistant |
|---|---|
| ![Reconciliation](docs/screenshots/reconciliation.png) | ![AI assistant](docs/screenshots/assistant.png) |

| Collections | What-if scenario |
|---|---|
| ![Collections](docs/screenshots/collections.png) | ![What-if scenario](docs/screenshots/what_if.png) |

![Approval Center](docs/screenshots/approvals.png)

### What makes it different

- **Priorities you can check.** "Collect first" is not a black box: the points for balance, age and payment
  history are shown for each invoice and add up to the score. Customers with fewer than three paid invoices
  are not judged.
- **What-if without risk.** A scenario runs on a copy of the forecast's inputs and is never saved.
- **Approval with evidence.** An agent's proposal states which invoices change and by how much. If a record
  changed in the meantime, only the matches that are still valid are applied.
- **Answers with a source.** Each answer names the records and the calculation behind it.

All screenshots show the running application with its synthetic demo data.

## Quick start (Windows PowerShell)

You need 64-bit Python 3.11, 3.12 or 3.13.

```powershell
git clone https://github.com/TimishBendale/finops-ai.git
cd finops-ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python run.py
```

On macOS or Linux, activate with `source .venv/bin/activate`.

The first start creates `.env` with random secrets, creates the database, loads demo data and starts
both servers. If a port is busy, the next free one is used and shown.

| | URL |
|---|---|
| Application | http://localhost:8501 |
| API | http://localhost:8000 |
| API documentation | http://localhost:8000/docs |
| Health check | http://localhost:8000/health |

### Demo accounts

Passwords are generated on your computer, so none are published here. Show yours with:

```powershell
python scripts/show_demo_accounts.py
```

| Email | Role | Can |
|---|---|---|
| admin@demo.example.com | Admin | Everything, including approvals, users and audit logs |
| accountant@demo.example.com | Accountant | Record data and prepare reconciliations, but not approve them |
| viewer@demo.example.com | Viewer | Read only |

## Database

SQLite is the default and needs no setup. To use **SQL Server**, install the ODBC driver, then edit
`.env` and run `python run.py` again:

```ini
DATABASE_TYPE=mssql
DB_SERVER=localhost
DB_NAME=FinOpsAI
DB_DRIVER=ODBC Driver 17 for SQL Server
DB_TRUSTED_CONNECTION=yes
```

The database is created if it is missing; an existing one is never dropped. If SQL Server is
unreachable, startup stops with an explanation. It never falls back to SQLite silently. See
[docs/setup.md](docs/setup.md) for SQL logins, all settings and troubleshooting.

## Architecture

```mermaid
flowchart LR
    U[Browser] --> S[Streamlit UI]
    S -- REST and JWT --> A[FastAPI routes]
    A --> V[Services<br/>rules, permissions, audit]
    A --> G[LangGraph agents]
    G -- 22 typed tools --> V
    V --> R[Repositories<br/>organization filter]
    R --> D[(SQL Server or SQLite)]
    G -. LLM mode only .-> L[Gemini or OpenAI]
```

The UI has no database access. Agents reach data only through the services the REST API uses, so
the same permission checks apply to a button click and to an AI request.

### Main tables

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ USERS : employs
    ORGANIZATIONS ||--o{ CUSTOMERS : bills
    ORGANIZATIONS ||--o{ EXPENSES : spends
    ORGANIZATIONS ||--o{ BANK_TRANSACTIONS : imports
    ORGANIZATIONS ||--o{ PENDING_APPROVALS : awaits
    CUSTOMERS ||--o{ INVOICES : receives
    INVOICES ||--|{ INVOICE_ITEMS : contains
    INVOICES ||--o{ PAYMENTS : "is paid by"
    BANK_TRANSACTIONS ||--o{ RECONCILIATION_RECORDS : "is matched in"
    INVOICES |o--o{ RECONCILIATION_RECORDS : matches
    PAYMENTS |o--o{ RECONCILIATION_RECORDS : matches
    EXPENSES |o--o{ RECONCILIATION_RECORDS : matches
```

All 17 tables and the money rules: [docs/database.md](docs/database.md).

### Agent workflow

```mermaid
flowchart TD
    I([Question]) --> V[validate_request] --> C[classify_intent] --> S{supervisor}
    S --> R[reporting_agent] & O[overdue_agent] & F[cash_flow_agent] & N[anomaly_agent] & B[reconciliation_agent]
    R & O & F & N & B <--> T[tool_execution]
    R & O & F & N & B --> S
    S -- proposals --> H[human_approval] --> P[response_generation]
    S -- done --> P --> E([Answer])
    V & S -- problem --> X[error_handler] --> E
```

Try these in the assistant:

- "Show overdue invoices, identify the three customers who owe the most, and draft payment reminders."
- "Predict my cash flow for the next 30 days."
- "Which expenses increased significantly?"
- "Which invoices should I collect first?"
- "What happens if expenses rise by 20%?"
- "How healthy are our finances?"
- "Match the unmatched bank transactions and approve the matches."

**LLM mode** is optional. Set `AI_MODE=llm`, `LLM_PROVIDER` and the matching API key in `.env`. The
figures needed for an answer are then sent to that provider. Details: [docs/ai_agents.md](docs/ai_agents.md).

## API example

```powershell
$login = Invoke-RestMethod http://localhost:8000/api/v1/auth/login -Method Post `
  -ContentType application/json `
  -Body '{"email":"viewer@demo.example.com","password":"YOUR_DEMO_PASSWORD"}'
$headers = @{ Authorization = "Bearer $($login.access_token)" }
Invoke-RestMethod "http://localhost:8000/api/v1/invoices?status=Overdue" -Headers $headers
```

All endpoints: [docs/api.md](docs/api.md) or `/docs` on the running server.

## Tests

```powershell
python -m pip install -r requirements-dev.txt
python scripts/run_tests.py               # unit and integration tests
python scripts/run_tests.py --coverage    # the same, with a coverage report
python scripts/run_tests.py --mssql       # the same on SQL Server, in the database FinOpsAI_Test
python scripts/run_tests.py --e2e         # browser tests
```

No option touches your data: every part uses its own temporary SQLite file or the separate SQL Server
test database. The browser tests use Playwright for Python with an installed Chrome or Edge. If you have
neither, run `python -m playwright install chromium` once. Node.js is not needed.

The CI workflow in [.github/workflows/ci.yml](.github/workflows/ci.yml) runs linting, tests on Python 3.11
to 3.13, the browser tests and a Docker build.

## Docker (optional)

```powershell
docker compose up --build
docker compose exec backend python scripts/show_demo_accounts.py
```

This runs the SQLite demo with a persistent volume. The image has no Microsoft ODBC driver.

## Project structure

```text
backend/app/
  agents/        LangGraph workflow, specialist agents, tools
  api/routes/    REST endpoints
  services/      Business rules, forecasting, reconciliation, reports
  repositories/  Organization-scoped queries
  models/        SQLAlchemy tables
  schemas/       Request and response validation
  core/          Configuration, permissions, security, logging
  database/      Connection, sessions, migrations at startup
frontend/        Streamlit pages, components and API client
alembic/         Database migrations
scripts/         Setup, seeding and test runner
sample_data/     A bank file to import
tests/           Unit, integration, agent and browser tests
docs/            Architecture, database, API, agents, setup
run.py           Starts everything
```

## Security

- Passwords are hashed with bcrypt. Tokens are short-lived and can be revoked on the server.
- Public registration needs an invite code and always creates a viewer.
- A page refresh keeps you signed in for up to 8 hours, through a single-use token in a
  `SameSite=Strict` cookie. Only its hash is stored, and logout revokes it. Streamlit cannot set
  `HttpOnly` cookies, so a script injection flaw could read the token; set `RESUME_SESSION_HOURS=0`
  if that trade-off is not acceptable.
- Accounts lock after repeated failed sign-ins, and important actions are written to an audit log.
- Secrets live only in `.env`, which Git ignores.
- For a real deployment, set `APP_ENV=production`, use your own secrets and serve it behind HTTPS.
  Demo data is never created in production.

## Limitations

- LLM mode is tested with simulated models. No test calls the real Gemini or OpenAI service, so check
  the model names in `.env` against your account.
- Exchange rates are typed in by hand; there is no rate service. Gain and loss are recorded on
  payments only, and open foreign balances are not revalued. Seeded demo data uses one currency.
- Reminders are drafted, not sent.
- Bank data comes from CSV files; there is no live bank connection.
- PDFs handle Latin, Greek, Cyrillic, Chinese, Japanese, Korean and Hindi. Right-to-left layout and
  other Indic scripts are not supported, and Hindi text copied out of a PDF comes out scrambled.
- The forecast is a transparent estimate, not a trained machine-learning model. Its accuracy against
  later results is not measured.
- The health score and collection priorities are simple rules on your own records, not credit ratings.
- Demo mode understands common English finance questions. It says so when it does not understand one.
- Customer lists in drop-down menus refresh within 20 seconds. Dashboard cards and the Approval Center
  refresh every 30 seconds; other pages when you act on them.
- The books-against-bank check compares only the dates your imported statements cover and leaves cash
  payments out.
- On SQL Server, a search for emoji alone matches every row, because the default collation ignores them.

## Possible next steps

Forecast accuracy tracking, proactive insights, bank feeds, an exchange-rate service, e-mail delivery of reminders, background jobs for large imports,
and single sign-on.

## License

[MIT](LICENSE). The bundled PDF fonts in [backend/app/assets/fonts](backend/app/assets/fonts) keep
their own licences: DejaVu, Droid Sans Fallback (Apache 2.0), NanumGothic and Hind (SIL OFL).
