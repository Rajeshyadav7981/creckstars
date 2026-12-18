"""wallet billing — DB-driven settings, packs, plans, payment orders, ad rewards

Hardens the points ledger (idempotency keys, reversal links, non-negative balance)
and adds the tables behind buying points, time-boxed plans and rewarded ads.

Revision ID: d5f7b2c8a641
Revises: c4e6a1b93f57
Create Date: 2026-11-10
"""
from alembic import op


revision = "d5f7b2c8a641"
down_revision = "c4e6a1b93f57"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE point_transactions ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(120)")
    op.execute("ALTER TABLE point_transactions ADD COLUMN IF NOT EXISTS meta JSONB")
    op.execute(
        "ALTER TABLE point_transactions ADD COLUMN IF NOT EXISTS reverses_id INTEGER "
        "REFERENCES point_transactions(id) ON DELETE SET NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_point_transactions_idem "
        "ON point_transactions (idempotency_key) WHERE idempotency_key IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_point_transactions_reverses "
        "ON point_transactions (reverses_id) WHERE reverses_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_point_transactions_ref "
        "ON point_transactions (ref_type, ref_id) WHERE ref_id IS NOT NULL"
    )
    op.execute("DROP INDEX IF EXISTS ix_point_transactions_user")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_point_transactions_user_id "
        "ON point_transactions (user_id, id DESC)"
    )

    op.execute("UPDATE users SET points = 0 WHERE points < 0")
    op.execute(
        """
        DO $$ BEGIN
            ALTER TABLE users ADD CONSTRAINT ck_users_points_non_negative CHECK (points >= 0);
        EXCEPTION WHEN duplicate_object THEN NULL; END $$
        """
    )

    op.execute(
        """
        INSERT INTO point_transactions (user_id, delta, reason, balance_after, idempotency_key)
        SELECT u.id, u.points - COALESCE(l.total, 0), 'opening_balance', u.points, 'opening_balance:' || u.id
        FROM users u
        LEFT JOIN (
            SELECT user_id, SUM(delta) AS total FROM point_transactions GROUP BY user_id
        ) l ON l.user_id = u.id
        WHERE u.points - COALESCE(l.total, 0) <> 0
        ON CONFLICT DO NOTHING
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS points_settings (
            key         VARCHAR(60) PRIMARY KEY,
            value       INTEGER NOT NULL CHECK (value >= 0),
            description TEXT,
            updated_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        INSERT INTO points_settings (key, value, description) VALUES
            ('signup_bonus', 500, 'Points granted on registration'),
            ('cost_match', 10, 'Points to create a standalone match'),
            ('cost_tournament', 100, 'Points to create a tournament'),
            ('cost_scheduled_match', 5, 'Points to start a tournament match (first toss)'),
            ('ad_reward_points', 5, 'Points earned per rewarded ad'),
            ('ad_daily_limit', 10, 'Rewarded ads a user can be paid for per day (0 disables ads)'),
            ('ad_cooldown_seconds', 30, 'Minimum gap between two rewarded ads'),
            ('ad_min_watch_seconds', 15, 'Minimum watch time before a demo ad can be claimed'),
            ('ad_session_ttl_seconds', 900, 'How long an ad session stays claimable')
        ON CONFLICT (key) DO NOTHING
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS point_packs (
            id           SERIAL PRIMARY KEY,
            code         VARCHAR(40) NOT NULL UNIQUE,
            name         VARCHAR(80) NOT NULL,
            points       INTEGER NOT NULL CHECK (points > 0),
            bonus_points INTEGER NOT NULL DEFAULT 0 CHECK (bonus_points >= 0),
            price_paise  INTEGER NOT NULL CHECK (price_paise > 0),
            currency     VARCHAR(3) NOT NULL DEFAULT 'INR',
            tag          VARCHAR(30),
            is_active    BOOLEAN NOT NULL DEFAULT TRUE,
            sort_order   INTEGER NOT NULL DEFAULT 0,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        INSERT INTO point_packs (code, name, points, bonus_points, price_paise, tag, sort_order) VALUES
            ('pack_100', 'Starter', 100, 0, 1900, NULL, 1),
            ('pack_300', 'Match Day', 300, 20, 4900, 'Popular', 2),
            ('pack_700', 'Tournament', 700, 80, 9900, 'Best value', 3),
            ('pack_1500', 'Season', 1500, 250, 19900, NULL, 4)
        ON CONFLICT (code) DO NOTHING
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS subscription_plans (
            id            SERIAL PRIMARY KEY,
            code          VARCHAR(40) NOT NULL UNIQUE,
            name          VARCHAR(80) NOT NULL,
            period_days   INTEGER NOT NULL CHECK (period_days > 0),
            price_paise   INTEGER NOT NULL CHECK (price_paise > 0),
            currency      VARCHAR(3) NOT NULL DEFAULT 'INR',
            bonus_points  INTEGER NOT NULL DEFAULT 0 CHECK (bonus_points >= 0),
            waives_costs  BOOLEAN NOT NULL DEFAULT TRUE,
            tag           VARCHAR(30),
            is_active     BOOLEAN NOT NULL DEFAULT TRUE,
            sort_order    INTEGER NOT NULL DEFAULT 0,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        INSERT INTO subscription_plans (code, name, period_days, price_paise, bonus_points, waives_costs, tag, sort_order) VALUES
            ('monthly', 'Monthly Pass', 30, 9900, 100, TRUE, NULL, 1),
            ('yearly', 'Yearly Pass', 365, 79900, 1500, TRUE, 'Save 33%', 2)
        ON CONFLICT (code) DO NOTHING
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS payment_orders (
            id                  SERIAL PRIMARY KEY,
            user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind                VARCHAR(10) NOT NULL CHECK (kind IN ('pack', 'plan')),
            item_id             INTEGER NOT NULL,
            item_code           VARCHAR(40) NOT NULL,
            item_name           VARCHAR(80) NOT NULL,
            points              INTEGER NOT NULL DEFAULT 0 CHECK (points >= 0),
            period_days         INTEGER,
            waives_costs        BOOLEAN NOT NULL DEFAULT FALSE,
            amount_paise        INTEGER NOT NULL CHECK (amount_paise > 0),
            currency            VARCHAR(3) NOT NULL DEFAULT 'INR',
            provider            VARCHAR(20) NOT NULL,
            provider_order_id   VARCHAR(80),
            provider_payment_id VARCHAR(80),
            checkout_token      VARCHAR(64) NOT NULL UNIQUE,
            status              VARCHAR(12) NOT NULL DEFAULT 'created'
                                CHECK (status IN ('created', 'paid', 'failed', 'refunded')),
            idempotency_key     VARCHAR(120),
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            paid_at             TIMESTAMPTZ,
            refunded_at         TIMESTAMPTZ
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_payment_orders_user ON payment_orders (user_id, id DESC)")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_orders_provider_order "
        "ON payment_orders (provider, provider_order_id) WHERE provider_order_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_orders_provider_payment "
        "ON payment_orders (provider, provider_payment_id) WHERE provider_payment_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_orders_user_idem "
        "ON payment_orders (user_id, idempotency_key) WHERE idempotency_key IS NOT NULL"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_subscriptions (
            id           SERIAL PRIMARY KEY,
            user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plan_id      INTEGER NOT NULL REFERENCES subscription_plans(id),
            order_id     INTEGER UNIQUE REFERENCES payment_orders(id) ON DELETE SET NULL,
            plan_name    VARCHAR(80) NOT NULL,
            waives_costs BOOLEAN NOT NULL DEFAULT TRUE,
            status       VARCHAR(12) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
            starts_at    TIMESTAMPTZ NOT NULL,
            ends_at      TIMESTAMPTZ NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            CHECK (ends_at > starts_at)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_user_subscriptions_active "
        "ON user_subscriptions (user_id, ends_at DESC) WHERE status = 'active'"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ad_reward_sessions (
            id              SERIAL PRIMARY KEY,
            user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            nonce           VARCHAR(64) NOT NULL UNIQUE,
            provider        VARCHAR(20) NOT NULL,
            provider_txn_id VARCHAR(120),
            points          INTEGER NOT NULL CHECK (points >= 0),
            status          VARCHAR(12) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'rewarded')),
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at      TIMESTAMPTZ NOT NULL,
            rewarded_at     TIMESTAMPTZ
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ad_reward_sessions_txn "
        "ON ad_reward_sessions (provider, provider_txn_id) WHERE provider_txn_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ad_reward_sessions_rewarded "
        "ON ad_reward_sessions (user_id, rewarded_at DESC) WHERE status = 'rewarded'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ad_reward_sessions_pending "
        "ON ad_reward_sessions (user_id, created_at DESC) WHERE status = 'pending'"
    )


def downgrade():
    op.execute("DROP TABLE IF EXISTS ad_reward_sessions")
    op.execute("DROP TABLE IF EXISTS user_subscriptions")
    op.execute("DROP TABLE IF EXISTS payment_orders")
    op.execute("DROP TABLE IF EXISTS subscription_plans")
    op.execute("DROP TABLE IF EXISTS point_packs")
    op.execute("DROP TABLE IF EXISTS points_settings")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_points_non_negative")
    op.execute("DROP INDEX IF EXISTS ix_point_transactions_user_id")
    op.execute("DROP INDEX IF EXISTS ix_point_transactions_ref")
    op.execute("DROP INDEX IF EXISTS uq_point_transactions_reverses")
    op.execute("DROP INDEX IF EXISTS uq_point_transactions_idem")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_point_transactions_user "
        "ON point_transactions (user_id, created_at DESC)"
    )
    op.execute("ALTER TABLE point_transactions DROP COLUMN IF EXISTS reverses_id")
    op.execute("ALTER TABLE point_transactions DROP COLUMN IF EXISTS meta")
    op.execute("ALTER TABLE point_transactions DROP COLUMN IF EXISTS idempotency_key")
