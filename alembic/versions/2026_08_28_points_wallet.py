"""points wallet — users.points + point_transactions ledger

Adds a credits/points balance to users (gates match & tournament creation) and a
ledger table for auditability and future redeem/buy top-ups. Existing users are
backfilled with the signup bonus so they can keep creating without interruption.

Revision ID: c4e6a1b93f57
Revises: b7d3f9a1c204
Create Date: 2026-08-28
"""
from alembic import op


revision = "c4e6a1b93f57"
down_revision = "b7d3f9a1c204"
branch_labels = None
depends_on = None


def upgrade():
    # 1. Balance column on users.
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS points INTEGER NOT NULL DEFAULT 0")

    # 2. Backfill existing accounts with the signup bonus (env-configurable at
    #    runtime; the migration uses the current default of 500 so accounts that
    #    predate the wallet aren't locked out of creating matches/tournaments).
    op.execute("UPDATE users SET points = 500 WHERE points = 0")

    # 3. Append-only ledger — every debit/credit is recorded for audit + future
    #    redeem/purchase flows. balance_after snapshots the running total.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS point_transactions (
            id            SERIAL PRIMARY KEY,
            user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            delta         INTEGER NOT NULL,
            reason        VARCHAR(40) NOT NULL,
            ref_type      VARCHAR(20),
            ref_id        INTEGER,
            balance_after INTEGER NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_point_transactions_user "
        "ON point_transactions (user_id, created_at DESC)"
    )


def downgrade():
    op.execute("DROP TABLE IF EXISTS point_transactions")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS points")
