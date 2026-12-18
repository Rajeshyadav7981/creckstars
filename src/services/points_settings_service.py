"""DB-driven wallet settings (costs, bonuses, ad rules) with a short Redis cache."""
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api.config import (
    POINTS_COST_MATCH, POINTS_COST_SCHEDULED_MATCH, POINTS_COST_TOURNAMENT, POINTS_SIGNUP_BONUS,
)
from src.database.postgres.repositories.points_repository import PointsRepository
from src.utils.cache import cached, invalidate

_CACHE_KEY = "wallet:settings"
_CACHE_TTL = 60

DEFAULTS: dict[str, int] = {
    "signup_bonus": POINTS_SIGNUP_BONUS,
    "cost_match": POINTS_COST_MATCH,
    "cost_tournament": POINTS_COST_TOURNAMENT,
    "cost_scheduled_match": POINTS_COST_SCHEDULED_MATCH,
    "ad_reward_points": 5,
    "ad_daily_limit": 10,
    "ad_cooldown_seconds": 30,
    "ad_min_watch_seconds": 15,
    "ad_session_ttl_seconds": 900,
}


class PointsSettingsService:
    @staticmethod
    async def get_all(session: AsyncSession) -> dict[str, int]:
        stored = await cached(_CACHE_KEY, _CACHE_TTL, lambda: PointsRepository.get_settings(session))
        return {**DEFAULTS, **{k: int(v) for k, v in (stored or {}).items() if k in DEFAULTS}}

    @staticmethod
    async def update(session: AsyncSession, values: dict[str, int], admin_id: int) -> dict[str, int]:
        await PointsRepository.upsert_settings(session, values, admin_id)
        await session.commit()
        await invalidate(_CACHE_KEY)
        return await PointsSettingsService.get_all(session)

    @staticmethod
    def costs(settings: dict[str, int]) -> dict[str, int]:
        return {
            "match": settings["cost_match"],
            "tournament": settings["cost_tournament"],
            "scheduled_match": settings["cost_scheduled_match"],
        }
