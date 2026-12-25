"""resume tokens for user sessions

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("user_sessions") as batch_op:
        batch_op.add_column(sa.Column("resume_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("resume_expires_at", sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f("ix_user_sessions_resume_hash"), ["resume_hash"])


def downgrade() -> None:
    with op.batch_alter_table("user_sessions") as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_sessions_resume_hash"))
        batch_op.drop_column("resume_expires_at")
        batch_op.drop_column("resume_hash")
