# Architecture

```mermaid
flowchart TB
    subgraph Frontend
      P[Streamlit pages] --> C[api_client]
    end
    subgraph Backend
      C -- HTTP --> R[API routes]
      R --> S[Services]
      R --> AI[AiService] --> G[LangGraph graph] --> T[Tools] --> S
      S --> Repo[Repositories] --> ORM[SQLAlchemy]
    end
    ORM --> DB[(SQL Server or SQLite)]
```

## Layers

| Layer | Responsibility |
|---|---|
| Pages | Display and input only |
| Routes | HTTP, validation through Pydantic, one service call |
| Services | Business rules, permission checks, transactions, audit entries |
| Repositories | Queries, always filtered by organization |
| Models | Tables and constraints |

`RequestContext` ties these together. It carries the database session, the signed-in user and the
settings for one request, and offers `require(permission)`, `transaction()` and `audit()`. Because
services receive it instead of a user id, code cannot forget which organization it works for.

## Design decisions

**Permissions are checked in services, not only in routes.** AI tools call services directly, so a
check in the route alone would leave a gap.

**"Overdue" is calculated, not stored.** The database stores the payment state. An invoice is overdue
when it is open and past its due date, so no nightly job is needed and the status is never stale.

**Money uses `Decimal`.** Columns are `DECIMAL(18,2)`, rounding is half-up, and tax is applied after
the discount.

**Concurrent payments are safe.** Recording a payment first locks the invoice row, then re-reads the
balance. An idempotency key makes a double click harmless. Invoice numbers come from an atomic counter
for each year.

**Duties are separated.** Accountants prepare reconciliations and enter expenses. Administrators
approve them and void payments.

**Sessions are revocable.** The JWT contains an id that must exist in `user_sessions`, so signing out or
deactivating a user takes effect immediately.

**A refresh keeps you signed in.** Login also returns a resume token. Each use issues a new JWT for the
same server session and replaces the token, within a fixed deadline from sign-in.

## Reconciliation

Each bank transaction is compared with recorded payments, open invoices and expenses. For an incoming
payment and an open invoice the score is:

| Evidence | Points |
|---|---|
| Invoice number in the reference or description | 45 |
| Amount equals the balance | 30 |
| Similar customer name | 15 |
| Plausible date | 10 |

A score of 75 or more is *Suggested*, 45 or more is *Needs Review*, and anything lower is *Unmatched*.
Reasons are stored with each score. Approval records or links the payment and updates the invoice in
one transaction.

## Forecast

Two separate inflows prevent double counting:

1. **Open invoices** are each scheduled once, at the due date plus the usual delay, multiplied by a
   collection probability that falls with age (95% when current, 20% after 90 days).
2. **New sales** use a weighted average of the last three complete months and only start after the
   average time from invoice to payment.

Outflows use the same weighted average of past expenses. The calculation is a pure function, so it is
tested without a database.

**What-if scenarios** change a copy of the same inputs, run the same pure function twice and compare the
results. Nothing is written.

## Collection priority

Each overdue invoice gets up to 100 points:

| Reason | Points |
|---|---|
| Balance, compared with the largest overdue balance | up to 40 |
| Days overdue, full points at 90 days | up to 35 |
| Share of the customer's invoices paid late before | up to 25 |

60 or more is *High*, 35 or more is *Medium*. A customer with fewer than three fully paid invoices gets half of
the history points and no judgement about a payment pattern.

## Financial health score

The score is the weighted average of five factors, each scaled from 0 to 100. Administrators can change the
weights in Settings. A factor without enough data is left out and the other weights are scaled up.

| Factor | Default weight | Scores 0 at | Scores 100 at |
|---|---|---|---|
| Collection rate | 30 | 60% | 95% |
| Overdue share of receivables | 25 | 60% | 0% |
| Months with positive cash flow | 20 | 0% | 100% |
| Expense growth | 15 | 30% | 0% |
| Share of the largest customer | 10 | 70% | 20% |

## Anomaly detection

Amounts are compared with the median and the median absolute deviation. Unlike a mean, these are not
distorted by the outlier being searched for. Values with a robust z-score above 3.5 are reported when at
least six samples exist. Duplicates are payments or expenses that agree on key fields within five days.
