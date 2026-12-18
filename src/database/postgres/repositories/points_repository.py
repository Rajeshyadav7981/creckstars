import json

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.postgres.schemas.points_schema import PointsSettingSchema, PointTransactionSchema
from src.database.postgres.schemas.user_schema import UserSchema

_APPLY_DELTA = text(
    """
    WITH upd AS (
        UPDATE users
           SET points = points + CAST(:delta AS integer)
         WHERE id = CAST(:user_id AS integer)
           AND points + CAST(:delta AS integer) >= 0
     RETURNING points
    )
    INSERT INTO point_transactions
        (user_id, delta, reason, ref_type, ref_id, balance_after, idempotency_key, meta, reverses_id)
    SELECT CAST(:user_id AS integer), CAST(:delta AS integer), CAST(:reason AS varchar),
           CAST(:ref_type AS varchar), CAST(:ref_id AS integer), upd.points,
           CAST(:idempotency_key AS varchar), CAST(:meta AS jsonb), CAST(:reverses_id AS integer)
      FROM upd
    RETURNING id, balance_after
    """
)

_REFUNDABLE_MATCH_DEBITS = text(
    """
    SELECT pt.id, pt.user_id, pt.delta, pt.ref_id
      FROM point_transactions pt
      JOIN matches m ON m.id = pt.ref_id
     WHERE pt.ref_type = 'match'
       AND pt.ref_id = ANY(CAST(:match_ids AS integer[]))
       AND pt.delta < 0
       AND m.status = ANY(CAST(:statuses AS varchar[]))
       AND NOT EXISTS (SELECT 1 FROM point_transactions r WHERE r.reverses_id = pt.id)
    """
)

_RECONCILE = text(
    """
    SELECT u.id AS user_id, u.points AS balance, COALESCE(l.total, 0) AS ledger_total
      FROM users u
      LEFT JOIN (SELECT user_id, SUM(delta) AS total FROM point_transactions GROUP BY user_id) l
        ON l.user_id = u.id
     WHERE u.points <> COALESCE(l.total, 0)
     ORDER BY u.id
     LIMIT :limit
    """
)


class PointsRepository:
    @staticmethod
    async def get_balance(session: AsyncSession, user_id: int) -> int | None:
        result = await session.execute(select(UserSchema.points).where(UserSchema.id == user_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def lock_balance(session: AsyncSession, user_id: int) -> int | None:
        result = await session.execute(
            select(UserSchema.points).where(UserSchema.id == user_id).with_for_update()
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def apply_delta(
        session: AsyncSession,
        user_id: int,
        delta: int,
        reason: str,
        ref_type: str | None = None,
        ref_id: int | None = None,
        idempotency_key: str | None = None,
        meta: dict | None = None,
        reverses_id: int | None = None,
    ):
        """Move the balance and write the ledger row in one statement. Returns
        (transaction_id, balance_after), or None when the balance would go
        negative or the user does not exist."""
        result = await session.execute(
            _APPLY_DELTA,
            {
                "user_id": user_id,
                "delta": delta,
                "reason": reason,
                "ref_type": ref_type,
                "ref_id": ref_id,
                "idempotency_key": idempotency_key,
                "meta": json.dumps(meta) if meta else None,
                "reverses_id": reverses_id,
            },
        )
        return result.first()

    @staticmethod
    async def find_by_idempotency_key(session: AsyncSession, key: str):
        result = await session.execute(
            select(
                PointTransactionSchema.id,
                PointTransactionSchema.user_id,
                PointTransactionSchema.balance_after,
            ).where(PointTransactionSchema.idempotency_key == key)
        )
        return result.first()

    @staticmethod
    async def list_transactions(session: AsyncSession, user_id: int, limit: int, offset: int = 0):
        t = PointTransactionSchema
        result = await session.execute(
            select(t.id, t.delta, t.reason, t.ref_type, t.ref_id, t.balance_after, t.meta, t.created_at)
            .where(t.user_id == user_id)
            .order_by(t.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return result.all()

    @staticmethod
    async def refundable_match_debits(session: AsyncSession, match_ids: list[int], statuses: list[str]):
        if not match_ids:
            return []
        result = await session.execute(
            _REFUNDABLE_MATCH_DEBITS, {"match_ids": match_ids, "statuses": statuses}
        )
        return result.all()

    @staticmethod
    async def get_settings(session: AsyncSession) -> dict[str, int]:
        result = await session.execute(select(PointsSettingSchema.key, PointsSettingSchema.value))
        return {row.key: row.value for row in result.all()}

    @staticmethod
    async def list_settings(session: AsyncSession):
        s = PointsSettingSchema
        result = await session.execute(
            select(s.key, s.value, s.description, s.updated_at).order_by(s.key)
        )
        return result.all()

    @staticmethod
    async def upsert_settings(session: AsyncSession, values: dict[str, int], updated_by: int) -> None:
        rows = [{"key": k, "value": v, "updated_by": updated_by} for k, v in values.items()]
        stmt = pg_insert(PointsSettingSchema).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[PointsSettingSchema.key],
            set_={
                "value": stmt.excluded.value,
                "updated_by": stmt.excluded.updated_by,
                "updated_at": text("now()"),
            },
        )
        await session.execute(stmt)

    @staticmethod
    async def reconcile(session: AsyncSession, limit: int = 100):
        result = await session.execute(_RECONCILE, {"limit": limit})
        return result.all()
