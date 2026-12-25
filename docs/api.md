# API reference

Base path: `/api/v1`. Interactive documentation is at `/docs` while the server runs.

- Send `Authorization: Bearer <token>` with every request except register, login and `/health`.
- Lists are paged with `page` and `page_size`, and return `items`, `total`, `page` and `pages`.
- Amounts are exact to two decimals. Dates use `YYYY-MM-DD`.
- Send an `Idempotency-Key` header (8 to 100 characters) with `POST /invoices`, `POST /expenses` or
  `POST /payments` to make retries safe: the same request returns the first record, and the same key
  with different data is rejected (409).

Errors share one shape:

```json
{"code": "validation_error", "message": "Amount must be greater than 0.", "details": []}
```

| Status | Meaning |
|---|---|
| 401 | Missing, expired or revoked token |
| 403 | Your role does not allow this |
| 404 | Not found in your organization |
| 409 | Conflicts with the current state, for example deleting a customer that has invoices |
| 422 | Invalid input or a broken business rule, for example paying more than the balance |
| 503 | Database unavailable |

## Authentication

| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/register` | Join an organization with its invite code. New accounts are always viewers. |
| POST | `/auth/login` | Exchange credentials for a JWT access token. |
| POST | `/auth/resume` | Restore a sign-in after a page refresh. Each resume token works once. |
| POST | `/auth/logout` | Revoke the current token. |
| GET | `/auth/me` | Profile and permissions of the signed-in user. |
| PUT | `/auth/me` | Change your display name. |
| POST | `/auth/change-password` | Change your password and sign out all other sessions. |
| GET | `/auth/sessions` | Your active sessions. |
| POST | `/auth/sessions/revoke-others` | Sign out everywhere except here. |

## Customers

| Method | Path | Purpose |
|---|---|---|
| GET | `/customers` | Search and filter customers. Sorted by company name unless `sort_by` is given. |
| POST | `/customers` | Add a customer. |
| GET | `/customers/export` | Download the filtered customer list. |
| GET | `/customers/{customer_id}` | Customer with balances, invoices and payment history. |
| PUT | `/customers/{customer_id}` | Replace a customer's details. |
| DELETE | `/customers/{customer_id}` | Delete a customer without financial records (409 otherwise). |
| POST | `/customers/{customer_id}/deactivate` | Stop new invoices while keeping history. |
| POST | `/customers/{customer_id}/activate` | Reactivate a customer. |

## Invoices

| Method | Path | Purpose |
|---|---|---|
| GET | `/invoices` | Filter by number, displayed status, customer and issue date. |
| POST | `/invoices` | Create an invoice. Number, totals and status are set by the server. |
| GET | `/invoices/export` | Download the filtered invoice list. |
| GET | `/invoices/{invoice_id}` | Invoice with items and payments. |
| PUT | `/invoices/{invoice_id}` | Edit a draft or unpaid invoice. |
| DELETE | `/invoices/{invoice_id}` | Delete a draft invoice. |
| POST | `/invoices/{invoice_id}/issue` | Issue a draft. |
| POST | `/invoices/{invoice_id}/cancel` | Cancel an invoice without payments. |
| GET | `/invoices/{invoice_id}/pdf` | Invoice as PDF. |

## Currencies

Invoices and expenses accept `currency` (three letters) and `exchange_rate` (how much of the base
currency one unit is worth). Omit both for the base currency. A payment uses its invoice's currency
and needs `exchange_rate` when that currency is foreign; so does approving a bank match that records
such a payment. Bank CSV files may add a `Currency` column, and matching never crosses currencies.
The base currency cannot change once invoices, expenses or bank transactions exist.

## Payments

| Method | Path | Purpose |
|---|---|---|
| GET | `/payments` | Filter by reference, invoice number, method, status, customer and date. |
| POST | `/payments` | Record a full or partial payment. |
| GET | `/payments/export` | Download the filtered payment list. |
| GET | `/payments/{payment_id}` | One payment. |
| GET | `/payments/{payment_id}/receipt` | Payment receipt as PDF. |
| POST | `/payments/{payment_id}/void` | Reverse a payment (administrators only). |

## Expenses

| Method | Path | Purpose |
|---|---|---|
| GET | `/expenses` | Search vendor, description and reference; filter by category, status and date. |
| POST | `/expenses` | Record an expense. |
| GET | `/expenses/analysis` | Totals per category and month, plus categories that rose recently. |
| GET | `/expenses/export` | Download the filtered expense list. |
| GET | `/expenses/{expense_id}` | One expense. |
| PUT | `/expenses/{expense_id}` | Edit an expense; approved ones only by administrators. |
| DELETE | `/expenses/{expense_id}` | Delete an expense. |
| POST | `/expenses/{expense_id}/approve` | Approve and lock an expense. |

## Dashboard

| Method | Path | Purpose |
|---|---|---|
| GET | `/dashboard/summary` | KPI values with the preceding period for comparison. |
| GET | `/dashboard/cash-flow` | Invoiced amount, cash in, cash out and net per month. |
| GET | `/dashboard/analytics` | Data for all dashboard charts. |
| GET | `/dashboard/health` | Financial health score with the evidence behind every factor. |

## Collections

| Method | Path | Purpose |
|---|---|---|
| GET | `/collections/priorities` | Overdue invoices ranked by an explained score. |
| GET | `/collections/behaviour` | How reliably each customer pays. |
| GET | `/collections/reminders/{customer_id}` | Payment reminder draft for a customer. Nothing is sent. |

## AI Assistant

| Method | Path | Purpose |
|---|---|---|
| GET | `/ai/status` | Active mode and provider. Never returns keys. |
| POST | `/ai/chat` | Ask the multi-agent assistant. |
| GET | `/ai/history` | Your conversations, and the messages of one when `session_id` is given. |
| DELETE | `/ai/history/{session_id}` | Delete one of your conversations. |
| POST | `/ai/forecast` | Cash forecast for up to 90 days, with assumptions. |
| POST | `/ai/scenario` | Compare the forecast with a what-if scenario. Nothing is saved. |
| POST | `/ai/anomalies` | Run all anomaly rules. |
| GET | `/ai/approvals` | Actions proposed by agents that await a decision; `include_decided=true` adds the history. |
| POST | `/ai/approvals/{approval_id}/decision` | Approve or decline a proposed action, with an optional `reason`. |

## Reconciliation

| Method | Path | Purpose |
|---|---|---|
| GET | `/reconciliation/template` | Sample CSV with the expected columns. |
| POST | `/reconciliation/import` | Upload a bank CSV. With `preview=true` the file is only validated. `date_order` is `auto` (default), `dmy` or `mdy`; an ambiguous date is rejected, never guessed. |
| POST | `/reconciliation/analyze` | Propose matches for unmatched transactions. |
| POST | `/reconciliation/match` | Propose a specific invoice for a transaction. |
| POST | `/reconciliation/approve` | Apply proposed matches (administrators only; not your own proposals when the second-approver rule is on). |
| POST | `/reconciliation/reject` | Decline proposed matches (accountants and administrators). |
| POST | `/reconciliation/transactions/{transaction_id}/reopen` | Put a rejected transaction back in the queue. |
| GET | `/reconciliation/history` | Proposals and decisions. |
| GET | `/reconciliation/transactions` | Imported bank transactions. |
| GET | `/reconciliation/summary` | Transactions per status. |
| GET | `/reconciliation/tie-out` | Books against the bank over the dates the statements cover: records with no bank line, bank lines with no record and the difference per currency. `start_date` and `end_date` narrow the dates. |
| GET | `/reconciliation/tie-out/export` | The same as CSV, Excel or PDF. |

## Reports

| Method | Path | Purpose |
|---|---|---|
| GET | `/reports/{report_type}` | Any report as JSON, PDF, Excel or CSV. |

Report types: `invoices`, `payments`, `outstanding`, `aging`, `customer-statement`, `cash-flow`, `income-expense`, `expenses`, `reconciliation`, `performance`. Choose the format with `?format=json`, `pdf`, `xlsx` or `csv`.

## Users

| Method | Path | Purpose |
|---|---|---|
| GET | `/users` | All users of your organization. |
| POST | `/users` | Create a user with any role. |
| PUT | `/users/{user_id}` | Change name, role or active state. |

## Settings

| Method | Path | Purpose |
|---|---|---|
| GET | `/settings` | Organization settings. |
| PUT | `/settings` | Change organization settings, including payment instructions on invoices and the second-approver rule. |
| POST | `/settings/invite-code` | Replace the invite code used for self-registration. |

## Audit

| Method | Path | Purpose |
|---|---|---|
| GET | `/audit-logs` | Audit trail, newest first. |

## Notifications

| Method | Path | Purpose |
|---|---|---|
| GET | `/notifications` | Latest notifications of the organization. |
| POST | `/notifications/read` | Mark every notification as read (accountants and administrators). |

## Health

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness plus a database round trip (503 when the database is down). |
