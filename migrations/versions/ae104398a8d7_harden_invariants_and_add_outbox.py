"""harden invariants and add outbox

Revision ID: ae104398a8d7
Revises: 05262fa021e6
Create Date: 2026-10-23 17:27:03.396127
"""
from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "ae104398a8d7"
down_revision: str | Sequence[str] | None = "05262fa021e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("aggregate_type", sa.String(length=30), nullable=False),
        sa.Column("aggregate_id", sa.String(length=40), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id"),
    )
    op.create_index(
        "ix_outbox_events_pending",
        "outbox_events",
        ["published_at", "failed_at", "next_attempt_at"],
        unique=False,
    )

    # Ledger denormalisation: every mutation now records whether it changed
    # balance (BALANCE) or locked funds (LOCKED).
    op.add_column(
        "ledger_entries",
        sa.Column("dimension", sa.String(length=8), nullable=True),
    )
    conn = op.get_bind()
    # Legacy lock entries were stored with the opposite sign. Normalise them and
    # then insert an opening DEPOSIT per account so that the ledger can be
    # reconciled back to account.balance.
    conn.execute(
        sa.text(
            "UPDATE ledger_entries SET dimension = 'LOCKED', amount = -amount "
            "WHERE entry_type IN ('RESERVE', 'UNRESERVE')"
        )
    )
    conn.execute(
        sa.text(
            "UPDATE ledger_entries SET dimension = 'BALANCE' "
            "WHERE dimension IS NULL"
        )
    )

    rows = conn.execute(
        sa.text(
            "SELECT ua.user_id, ua.asset, ua.balance, "
            "COALESCE((SELECT SUM(le.amount) FROM ledger_entries le "
            "          WHERE le.user_id = ua.user_id AND le.asset = ua.asset "
            "          AND le.dimension = 'BALANCE'), 0) AS balance_delta "
            "FROM user_accounts ua"
        )
    ).fetchall()
    for user_id, asset, balance, balance_delta in rows:
        deposit = Decimal(balance) - Decimal(balance_delta)
        if deposit != 0:
            conn.execute(
                sa.text(
                    "INSERT INTO ledger_entries "
                    "(user_id, asset, dimension, entry_type, amount, reference, note, created_at) "
                    "VALUES (:user_id, :asset, 'BALANCE', 'DEPOSIT', :amount, 'seed', "
                    "'Opening balance', now())"
                ),
                {
                    "user_id": user_id,
                    "asset": asset,
                    "amount": deposit,
                },
            )

    op.alter_column("ledger_entries", "dimension", nullable=False)
    op.create_index(
        "ix_ledger_entries_user_asset_id",
        "ledger_entries",
        ["user_id", "asset", "id"],
        unique=False,
    )

    op.alter_column(
        "markets",
        "active",
        existing_type=sa.VARCHAR(length=8),
        type_=sa.Boolean(),
        existing_nullable=False,
        postgresql_using="active = 'true'",
        server_default=sa.text("true"),
    )
    op.add_column(
        "orders", sa.Column("request_hash", sa.String(length=64), nullable=True)
    )
    op.create_index("ix_orders_status", "orders", ["status"], unique=False)
    op.create_index(
        "ix_trades_market_id_id", "trades", ["market_id", "id"], unique=False
    )

    op.create_check_constraint(
        "ck_user_accounts_balance_non_negative", "user_accounts", "balance >= 0"
    )
    op.create_check_constraint(
        "ck_user_accounts_locked_non_negative", "user_accounts", "locked >= 0"
    )
    op.create_check_constraint(
        "ck_user_accounts_locked_lte_balance", "user_accounts", "locked <= balance"
    )
    op.create_check_constraint(
        "ck_orders_quantity_positive", "orders", "quantity > 0"
    )
    op.create_check_constraint("ck_orders_price_positive", "orders", "price > 0")
    op.create_check_constraint(
        "ck_orders_remaining_non_negative", "orders", "remaining_qty >= 0"
    )
    op.create_check_constraint(
        "ck_orders_remaining_lte_quantity", "orders", "remaining_qty <= quantity"
    )
    op.create_check_constraint(
        "ck_orders_side", "orders", "side IN ('BUY', 'SELL')"
    )
    op.create_check_constraint(
        "ck_orders_status",
        "orders",
        "status IN ('OPEN', 'PARTIAL', 'FILLED', 'CANCELLED')",
    )
    op.create_check_constraint(
        "ck_trades_quantity_positive", "trades", "quantity > 0"
    )
    op.create_check_constraint("ck_trades_price_positive", "trades", "price > 0")
    op.create_check_constraint(
        "ck_ledger_entries_dimension",
        "ledger_entries",
        "dimension IN ('BALANCE', 'LOCKED')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_ledger_entries_dimension", "ledger_entries", type_="check")
    op.drop_constraint("ck_trades_price_positive", "trades", type_="check")
    op.drop_constraint("ck_trades_quantity_positive", "trades", type_="check")
    op.drop_constraint("ck_orders_status", "orders", type_="check")
    op.drop_constraint("ck_orders_side", "orders", type_="check")
    op.drop_constraint("ck_orders_remaining_lte_quantity", "orders", type_="check")
    op.drop_constraint("ck_orders_remaining_non_negative", "orders", type_="check")
    op.drop_constraint("ck_orders_price_positive", "orders", type_="check")
    op.drop_constraint("ck_orders_quantity_positive", "orders", type_="check")
    op.drop_constraint("ck_user_accounts_locked_lte_balance", "user_accounts", type_="check")
    op.drop_constraint("ck_user_accounts_locked_non_negative", "user_accounts", type_="check")
    op.drop_constraint("ck_user_accounts_balance_non_negative", "user_accounts", type_="check")

    op.drop_index("ix_trades_market_id_id", table_name="trades")
    op.drop_index("ix_orders_status", table_name="orders")
    op.drop_column("orders", "request_hash")
    op.alter_column(
        "markets",
        "active",
        existing_type=sa.Boolean(),
        type_=sa.VARCHAR(length=8),
        existing_nullable=False,
        postgresql_using="CASE WHEN active THEN 'true' ELSE 'false' END",
        server_default=None,
    )

    conn = op.get_bind()
    conn.execute(
        sa.text(
            "DELETE FROM ledger_entries "
            "WHERE entry_type = 'DEPOSIT' AND reference = 'seed'"
        )
    )
    conn.execute(
        sa.text(
            "UPDATE ledger_entries SET amount = -amount, dimension = NULL "
            "WHERE entry_type IN ('RESERVE', 'UNRESERVE')"
        )
    )
    op.drop_index("ix_ledger_entries_user_asset_id", table_name="ledger_entries")
    op.drop_column("ledger_entries", "dimension")

    op.drop_index("ix_outbox_events_pending", table_name="outbox_events")
    op.drop_table("outbox_events")
