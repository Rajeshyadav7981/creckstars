from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.postgres.schemas.ad_reward_schema import AdRewardSessionSchema


class AdRewardRepository:
    @staticmethod
    async def usage(session: AsyncSession, user_id: int, day_start: datetime, since: datetime):
        """(rewards counted for the current day, time of the latest reward) in one scan
        of the partial rewarded index."""
        a = AdRewardSessionSchema
        result = await session.execute(
            select(
                func.count().filter(a.rewarded_at >= day_start),
                func.max(a.rewarded_at),
            ).where(a.user_id == user_id, a.status == "rewarded", a.rewarded_at >= since)
        )
        count, last = result.one()
        return int(count or 0), last

    @staticmethod
    async def create(session: AsyncSession, data: dict) -> AdRewardSessionSchema:
        row = AdRewardSessionSchema(**data)
        session.add(row)
        await session.flush()
        return row

    @staticmethod
    async def get_by_nonce(session: AsyncSession, nonce: str) -> AdRewardSessionSchema | None:
        result = await session.execute(
            select(AdRewardSessionSchema).where(AdRewardSessionSchema.nonce == nonce)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def claim(session: AsyncSession, session_id: int, provider_txn_id: str | None) -> bool:
        """Flip a pending session to rewarded. False when it was already claimed."""
        a = AdRewardSessionSchema
        result = await session.execute(
            update(a)
            .where(a.id == session_id, a.status == "pending")
            .values(status="rewarded", rewarded_at=func.now(), provider_txn_id=provider_txn_id)
            .returning(a.id)
        )
        return result.scalar_one_or_none() is not None

    @staticmethod
    async def txn_seen(session: AsyncSession, provider: str, provider_txn_id: str) -> bool:
        a = AdRewardSessionSchema
        result = await session.execute(
            select(a.id).where(a.provider == provider, a.provider_txn_id == provider_txn_id).limit(1)
        )
        return result.first() is not None
