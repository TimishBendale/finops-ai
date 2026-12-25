"""repeat-safe records, second approver and payment instructions

Adds columns and indexes only; no existing row changes.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_ONCE_ONLY = ("invoices", "expenses")


def upgrade() -> None:
    for table in _ONCE_ONLY:
        op.add_column(table, sa.Column("idempotency_key", sa.String(100), nullable=True))
        op.add_column(table, sa.Column("request_hash", sa.String(64), nullable=True))
        # SQL Server treats NULLs as equal in unique indexes, hence the filter.
        op.create_index(
            f"uq_{table}_organization_id_idempotency_key",
            table,
            ["organization_id", "idempotency_key"],
            unique=True,
            mssql_where=sa.text("idempotency_key IS NOT NULL"),
            sqlite_where=sa.text("idempotency_key IS NOT NULL"),
        )
    op.add_column(
        "organization_settings",
        sa.Column("require_second_approver", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "organization_settings",
        sa.Column("payment_instructions", sa.Unicode(600), nullable=False, server_default=""),
    )
    # No foreign key: SQLite cannot add one without rebuilding the table, and users are never deleted.
    op.add_column("reconciliation_records", sa.Column("proposed_by_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("reconciliation_records", "proposed_by_id")
    op.drop_column("organization_settings", "payment_instructions", mssql_drop_default=True)
    op.drop_column("organization_settings", "require_second_approver", mssql_drop_default=True)
    for table in _ONCE_ONLY:
        op.drop_index(f"uq_{table}_organization_id_idempotency_key", table_name=table)
        op.drop_column(table, "request_hash")
        op.drop_column(table, "idempotency_key")
