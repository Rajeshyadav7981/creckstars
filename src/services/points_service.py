"""Points wallet — debit/credit a user's balance with an append-only ledger.

Debits (charge) gate match & tournament creation; credits fund the signup bonus
today and redeem/purchase top-ups later. Every movement writes a point_transactions
row so balances stay auditable. Methods run on the caller's session and do NOT
commit — the surrounding request transaction owns the commit/rollback.
"""
from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.postgres.schemas.user_schema import UserSchema


class InsufficientPoints(HTTPException):
    def __init__(self, need: int, have: int):
        super().__init__(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=f"Not enough points. This needs {need} points and you have {have}.",
        )


class PointsService:
    @staticmethod
    async def get_balance(session: AsyncSession, user_id: int) -> int:
        r = await session.execute(select(UserSchema.points).where(UserSchema.id == user_id))
        return int(r.scalar_one_or_none() or 0)

    @staticmethod
    async def _ledger(session, user_id, delta, reason, ref_type, ref_id, balance_after):
        await session.execute(
            text(
                "INSERT INTO point_transactions (user_id, delta, reason, ref_type, ref_id, balance_after) "
                "VALUES (:u, :d, :r, :rt, :ri, :ba)"
            ),
            {"u": user_id, "d": delta, "r": reason, "rt": ref_type, "ri": ref_id, "ba": balance_after},
        )

    @staticmethod
    async def _bust_cache(user_id):
        try:
            from src.database.redis.redis_client import redis_client
            rc = await redis_client.get_client()
            if rc:
                await rc.delete(f"user:{user_id}")
        except Exception:
            pass

    @staticmethod
    async def charge(session, user_id, amount, reason, ref_type=None, ref_id=None) -> int:
        """Deduct `amount` from the user's balance atomically. Raises 402 if the
        balance is too low (nothing is deducted). Returns the new balance."""
        if amount <= 0:
            return await PointsService.get_balance(session, user_id)
        res = await session.execute(
            text("UPDATE users SET points = points - :a WHERE id = :u AND points >= :a RETURNING points"),
            {"a": amount, "u": user_id},
        )
        new_bal = res.scalar_one_or_none()
        if new_bal is None:
            raise InsufficientPoints(amount, await PointsService.get_balance(session, user_id))
        await PointsService._ledger(session, user_id, -amount, reason, ref_type, ref_id, int(new_bal))
        await PointsService._bust_cache(user_id)
        return int(new_bal)

    @staticmethod
    async def credit(session, user_id, amount, reason, ref_type=None, ref_id=None) -> int:
        """Add `amount` to the user's balance. Returns the new balance."""
        if amount <= 0:
            return await PointsService.get_balance(session, user_id)
        res = await session.execute(
            text("UPDATE users SET points = points + :a WHERE id = :u RETURNING points"),
            {"a": amount, "u": user_id},
        )
        new_bal = res.scalar_one_or_none()
        if new_bal is None:
            return 0
        await PointsService._ledger(session, user_id, amount, reason, ref_type, ref_id, int(new_bal))
        await PointsService._bust_cache(user_id)
        return int(new_bal)

    @staticmethod
    async def transactions(session, user_id, limit=50, offset=0):
        r = await session.execute(
            text(
                "SELECT id, delta, reason, ref_type, ref_id, balance_after, created_at "
                "FROM point_transactions WHERE user_id = :u ORDER BY id DESC LIMIT :l OFFSET :o"
            ),
            {"u": user_id, "l": limit, "o": offset},
        )
        return [
            {
                "id": row.id, "delta": row.delta, "reason": row.reason,
                "ref_type": row.ref_type, "ref_id": row.ref_id,
                "balance_after": row.balance_after,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in r.all()
        ]
