"""add deposits

Revision ID: d8f3a1c6b2e4
Revises: c4a8e2f91b70
Create Date: 2026-10-24 11:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8f3a1c6b2e4"
down_revision: str | Sequence[str] | None = "c4a8e2f91b70"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "deposits",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("asset", sa.String(length=12), nullable=False),
        sa.Column("amount", sa.Numeric(precision=24, scale=8), nullable=False),
        sa.Column("idempotency_key", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="ck_deposits_amount_positive"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_deposits_user_idempotency_key",
        ),
    )
    op.create_index("ix_deposits_user_id", "deposits", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_deposits_user_id", table_name="deposits")
    op.drop_table("deposits")
