"""per-record currency and exchange rate

Existing records are in the organization's currency, so their rate is 1 and
their base amounts equal their amounts.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_RATED = ("invoices", "payments", "expenses")
_BASE_COLUMNS = {
    "invoices": {"base_total": "total_amount", "base_paid": "amount_paid"},
    "payments": {"base_amount": "amount"},
    "expenses": {"base_amount": "amount"},
}


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(18, 2), nullable=False, server_default="0")


def upgrade() -> None:
    # Plain ADD COLUMN keeps SQLite from rebuilding the tables and their indexes.
    for table in (*_RATED, "bank_transactions"):
        op.add_column(table, sa.Column("currency", sa.String(3), nullable=False, server_default="USD"))
        op.execute(
            f"UPDATE {table} SET currency = COALESCE((SELECT s.currency_code FROM organization_settings s "  # noqa: S608
            f"WHERE s.organization_id = {table}.organization_id), 'USD')"
        )
    for table in _RATED:
        op.add_column(table, sa.Column("exchange_rate", sa.Numeric(18, 6), nullable=False, server_default="1"))
        for base, source in _BASE_COLUMNS[table].items():
            op.add_column(table, _money(base))
            op.execute(f"UPDATE {table} SET {base} = {source}")  # noqa: S608
    op.add_column("payments", _money("exchange_difference"))


def downgrade() -> None:
    def drop(table: str, column: str) -> None:
        op.drop_column(table, column, mssql_drop_default=True)

    drop("payments", "exchange_difference")
    for table in _RATED:
        for base in _BASE_COLUMNS[table]:
            drop(table, base)
        drop(table, "exchange_rate")
    for table in (*_RATED, "bank_transactions"):
        drop(table, "currency")
