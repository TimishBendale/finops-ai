# Database

There are 17 tables, created by Alembic migrations. The same schema runs on SQL Server and SQLite.

```mermaid
erDiagram
    ORGANIZATIONS ||--|| ORGANIZATION_SETTINGS : has
    ORGANIZATIONS ||--o{ USERS : employs
    ORGANIZATIONS ||--o{ CUSTOMERS : bills
    ORGANIZATIONS ||--o{ EXPENSES : spends
    ORGANIZATIONS ||--o{ BANK_TRANSACTIONS : imports
    ORGANIZATIONS ||--o{ INVOICE_SEQUENCES : numbers
    ORGANIZATIONS ||--o{ NOTIFICATIONS : receives
    ORGANIZATIONS ||--o{ PENDING_APPROVALS : awaits
    USERS ||--o{ USER_SESSIONS : opens
    USERS ||--o{ CHAT_SESSIONS : owns
    USERS |o--o{ AUDIT_LOGS : causes
    CUSTOMERS ||--o{ INVOICES : receives
    INVOICES ||--|{ INVOICE_ITEMS : contains
    INVOICES ||--o{ PAYMENTS : "is paid by"
    CUSTOMERS ||--o{ PAYMENTS : makes
    CHAT_SESSIONS ||--o{ CHAT_MESSAGES : contains
    BANK_TRANSACTIONS ||--o{ RECONCILIATION_RECORDS : "is matched in"
    INVOICES |o--o{ RECONCILIATION_RECORDS : matches
    PAYMENTS |o--o{ RECONCILIATION_RECORDS : matches
    EXPENSES |o--o{ RECONCILIATION_RECORDS : matches

    INVOICES {
        int id PK
        string invoice_number
        int customer_id FK
        date issue_date
        date due_date
        decimal total_amount
        decimal amount_paid
        string payment_state
        string idempotency_key
        int organization_id FK
    }
    PAYMENTS {
        int id PK
        int invoice_id FK
        decimal amount
        string transaction_reference
        string idempotency_key
        string status
    }
    RECONCILIATION_RECORDS {
        int id PK
        int bank_transaction_id FK
        decimal confidence
        json reasons
        string status
        int proposed_by_id
    }
```

## Conventions

- Business tables carry `organization_id`, and queries filter by it.
- Amounts are `DECIMAL(18,2)`. Timestamps are stored in UTC.
- Invoices, payments and expenses keep their `currency`, an `exchange_rate` (`DECIMAL(18,6)`, base
  currency per unit) and base-currency amounts. Every total uses the base amounts, which are derived
  whenever a record is saved. A payment also stores `exchange_difference`: its value at the payment
  rate minus its value at the invoice rate.
- Foreign keys use `NO ACTION`. Financial history is cancelled or voided, not deleted.
- `audit_logs` is append-only in the application.
- Invoices, expenses and payments may carry an `idempotency_key` that is unique per organization, so a
  repeated request cannot create a second record.
- `organization_settings` also holds the payment instructions printed on invoices and the
  second-approver rule; `reconciliation_records.proposed_by_id` records who proposed a match.

## Migrations

`python run.py` applies pending migrations. To work with them directly:

```powershell
python -m alembic current
python -m alembic upgrade head
python -m alembic revision --autogenerate -m "describe the change"
```

## Demo data

The seed creates 25 customers and about a year of invoices, payments, expenses and bank transactions.
It is synthetic, the same on every run relative to the current date, and skipped if the demo
organization already exists. It refuses to run when `APP_ENV=production`.
