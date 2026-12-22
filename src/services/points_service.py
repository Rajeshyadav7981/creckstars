"""Points wallet — every balance change goes through here and lands in the ledger.

Methods run on the caller's session and do not commit: the surrounding request
transaction owns commit/rollback, so a charge and the thing it pays for succeed or
fail together.
"""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api import config
from src.database.postgres.repositories.billing_repository import BillingRepository
from src.database.postgres.repositories.points_repository import PointsRepository
from src.services.points_settings_service import PointsSettingsService
from src.utils.logger import get_logger

logger = get_logger(__name__)

# action -> (settings key, ledger reason, ledger ref_type)
_ACTIONS = {
    "match": ("cost_match", "match_create", "match"),
    "tournament": ("cost_tournament", "tournament_create", "tournament"),
    "scheduled_match": ("cost_scheduled_match", "scheduled_match_start", "match"),
}
_REFUNDABLE_MATCH_STATUSES = ["upcoming", "toss"]


class InsufficientPoints(HTTPException):
    def __init__(self, need: int, have: int):
        super().__init__(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=f"Not enough points. This needs {need} points and you have {have}.",
        )


class PointsService:
    @staticmethod
    async def get_balance(session: AsyncSession, user_id: int) -> int:
        return int(await PointsRepository.get_balance(session, user_id) or 0)

    @staticmethod
    async def _bust_cache(user_id: int) -> None:
        try:
            from src.database.redis.redis_client import redis_client
            rc = await redis_client.get_client()
            if rc:
                await rc.delete(f"user:{user_id}")
        except Exception:
            pass

    @staticmethod
    async def _move(session, user_id, delta, reason, ref_type, ref_id, idempotency_key, meta, reverses_id=None) -> int:
        if idempotency_key:
            existing = await PointsRepository.find_by_idempotency_key(session, idempotency_key)
            if existing:
                if existing.user_id != user_id:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Duplicate wallet operation")
                return int(existing.balance_after)
        row = await PointsRepository.apply_delta(
            session, user_id, delta, reason, ref_type, ref_id, idempotency_key, meta, reverses_id,
        )
        if row is None:
            balance = await PointsRepository.get_balance(session, user_id)
            if balance is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
            raise InsufficientPoints(-delta, int(balance))
        await PointsService._bust_cache(user_id)
        return int(row.balance_after)

    @staticmethod
    async def charge(session, user_id, amount, reason, ref_type=None, ref_id=None,
                     idempotency_key=None, meta=None) -> int:
        """Deduct `amount`. Raises 402 (nothing deducted) when the balance is too low."""
        if amount <= 0:
            return await PointsService.get_balance(session, user_id)
        return await PointsService._move(session, user_id, -amount, reason, ref_type, ref_id, idempotency_key, meta)

    @staticmethod
    async def credit(session, user_id, amount, reason, ref_type=None, ref_id=None,
                     idempotency_key=None, meta=None) -> int:
        if amount <= 0:
            return await PointsService.get_balance(session, user_id)
        return await PointsService._move(session, user_id, amount, reason, ref_type, ref_id, idempotency_key, meta)

    @staticmethod
    async def charge_action(session: AsyncSession, user_id: int, action: str, ref_id: int) -> int:
        """Charge the configured cost of `action` against the entity it pays for.
        One charge per entity (idempotent on the ref); an active plan that waives
        costs records a zero-value ledger row instead."""
        if not config.POINTS_ENABLED:
            return await PointsService.get_balance(session, user_id)
        cost_key, reason, ref_type = _ACTIONS[action]
        settings = await PointsSettingsService.get_all(session)
        cost = settings[cost_key]
        if cost <= 0:
            return await PointsService.get_balance(session, user_id)
        key = f"{reason}:{ref_id}"
        sub = await BillingRepository.active_subscription(session, user_id, datetime.now(timezone.utc))
        if sub and sub.waives_costs:
            return await PointsService._move(
                session, user_id, 0, reason, ref_type, ref_id, key,
                {"waived": cost, "plan": sub.plan_name},
            )
        return await PointsService.charge(session, user_id, cost, reason, ref_type, ref_id, key)

    @staticmethod
    async def grant_signup_bonus(session: AsyncSession, user_id: int) -> int:
        settings = await PointsSettingsService.get_all(session)
        return await PointsService.credit(
            session, user_id, settings["signup_bonus"], "signup_bonus",
            idempotency_key=f"signup_bonus:{user_id}",
        )

    @staticmethod
    async def refund_unstarted_matches(session: AsyncSession, match_ids: list[int]) -> int:
        """Give back what was charged for matches that never started. Call before
        the match rows are deleted. Returns the number of refunds written."""
        debits = await PointsRepository.refundable_match_debits(session, match_ids, _REFUNDABLE_MATCH_STATUSES)
        for d in debits:
            await PointsService._move(
                session, d.user_id, -d.delta, "refund", "match", d.ref_id,
                f"refund:{d.id}", None, reverses_id=d.id,
            )
        return len(debits)

    @staticmethod
    async def claw_back(session, user_id, amount, reason, ref_type, ref_id, idempotency_key) -> int:
        """Remove up to `amount` (never below zero) — used when a purchase is refunded."""
        balance = await PointsRepository.lock_balance(session, user_id)
        take = min(int(balance or 0), amount)
        if take <= 0:
            return int(balance or 0)
        return await PointsService._move(
            session, user_id, -take, reason, ref_type, ref_id, idempotency_key,
            {"requested": amount} if take != amount else None,
        )

    @staticmethod
    async def transactions(session: AsyncSession, user_id: int, limit: int = 50, offset: int = 0) -> list[dict]:
        rows = await PointsRepository.list_transactions(session, user_id, limit, offset)
        return [
            {
                "id": r.id, "delta": r.delta, "reason": r.reason,
                "ref_type": r.ref_type, "ref_id": r.ref_id,
                "balance_after": r.balance_after,
                "waived": (r.meta or {}).get("waived"),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
