# Setup and configuration

## Install and run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python run.py
```

| Command | Purpose |
|---|---|
| `python run.py` | Prepare everything and start both servers. Ctrl+C stops them. |
| `python run.py --check` | Prepare and verify, then exit |
| `python run.py --no-seed` | Start without demo data |
| `python scripts/check_environment.py` | Report on Python, packages, driver and configuration |
| `python scripts/test_connection.py` | Test the configured database |
| `python scripts/show_demo_accounts.py` | Show the generated demo passwords |
| `python scripts/seed_data.py --reset-demo-passwords` | Apply the demo passwords from `.env` |
| `python scripts/run_tests.py` | Run the automated tests; `--help` lists the options |
| `python scripts/create_admin.py` | Create a real organization and its first administrator |

To start the servers separately (after `python run.py --check`), use two terminals:

```powershell
python -m uvicorn backend.app.main:app --reload
python -m streamlit run frontend/app.py
```

## SQL Server

1. Install "ODBC Driver 17 for SQL Server" (64-bit). Driver 18 also works if you change `DB_DRIVER`.
2. Set `DATABASE_TYPE=mssql` and `DB_SERVER` in `.env`. Use `localhost` for a default instance or
   `localhost\SQLEXPRESS` for a named one.
3. Choose the login type:
   - Windows authentication: `DB_TRUSTED_CONNECTION=yes`
   - SQL login: `DB_TRUSTED_CONNECTION=no`, plus `DB_USERNAME` and `DB_PASSWORD`
4. Run `python run.py`. If your login may not create databases, ask an administrator to run
   [sql/create_database.sql](../sql/create_database.sql) first.

`DB_TRUST_SERVER_CERTIFICATE=yes` is for local development only. The application refuses it when
`APP_ENV=production`.

Example queries for SQL Server Management Studio are in [sql/sample_queries.sql](../sql/sample_queries.sql).

## Settings in `.env`

| Name | Meaning |
|---|---|
| `APP_ENV` | `development` or `production`. Production disables demo data and generated secrets. |
| `LOG_LEVEL` | For example `INFO` or `WARNING` |
| `DATABASE_TYPE` | `sqlite` or `mssql` |
| `SQLITE_PATH` | SQLite file, relative to the project |
| `DB_*` | SQL Server connection |
| `BACKEND_HOST`, `BACKEND_PORT`, `FRONTEND_PORT` | Server addresses |
| `API_BASE_URL` | Backend address used by the UI. `run.py` sets it. |
| `AI_MODE` | `demo` (offline rules) or `llm` |
| `LLM_PROVIDER` | `gemini` or `openai` |
| `GEMINI_API_KEY`, `OPENAI_API_KEY` | Key for the chosen provider |
| `GEMINI_MODEL`, `OPENAI_MODEL` | Model names; change them to a model your account offers |
| `JWT_SECRET_KEY` | At least 32 characters. Generated in development. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Lifetime of one access token; the UI renews it until `RESUME_SESSION_HOURS` is over |
| `RESUME_SESSION_HOURS` | How long a page refresh restores a sign-in (default 8). `0` turns it off. |
| `SEED_DEMO_DATA` | Whether to create demo data in development |
| `DEMO_*_PASSWORD` | Generated when empty |

## Troubleshooting

| Problem | Solution |
|---|---|
| "Running scripts is disabled on this system" | Allow scripts for the current window only: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`. Or skip activation and use `.\.venv\Scripts\python.exe run.py`. |
| ODBC driver not found | Install the 64-bit driver and check that `DB_DRIVER` matches its name exactly |
| Login failed or server not found | Check that the SQL Server service runs and that `DB_SERVER` is right, then run `python scripts/test_connection.py` |
| SQL Server pauses for a few seconds | Look in the SQL Server error log for "process memory has been paged out". Set a sensible *max server memory*, and consider granting the service account *Lock pages in memory*. |
| Port in use | `run.py` picks the next free port and prints it |
| Demo password rejected | `python scripts/seed_data.py --reset-demo-passwords` |
| Signed out after a refresh | The sign-in is older than `RESUME_SESSION_HOURS`, or cookies are blocked |
| "Session expired" within that time | Another tab renewed the sign-in; reload the page |
| Bank CSV dates rejected | Excel rewrites dates when it saves. Choose the date order on the import tab, or format the column as `yyyy-mm-dd` |
| "LLM mode is on but no API key" | Add the key, or set `AI_MODE=demo` |

## Docker

`docker compose up --build` starts the SQLite demo. Data is kept in the `finops-data` volume;
`docker compose down --volumes` deletes it. Demo passwords are generated again when the backend
container is recreated. To use SQL Server from a container you would need to add the Microsoft ODBC
driver to the image, enable TCP on the server and use a SQL login.
