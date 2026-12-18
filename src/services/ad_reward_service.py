"""Rewarded ads: the server issues a one-time session, and points are granted
only when that session is redeemed — by AdMob's signed server callback, or by
the timed demo ad when no ad network is configured."""
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api.config import ADMOB_SSV_ENABLED, ADS_DEMO_ENABLED, WALLET_TIMEZONE
from src.database.postgres.repositories.ad_reward_repository import AdRewardRepository
from src.database.postgres.repositories.points_repository import PointsRepository
from src.database.postgres.schemas.ad_reward_schema import AdRewardSessionSchema
from src.services.points_service import PointsService
from src.services.points_settings_service import PointsSettingsService
from src.utils.logger import get_logger

logger = get_logger(__name__)

ADMOB = "admob"
DEMO = "demo"
_TZ = ZoneInfo(WALLET_TIMEZONE)


def active_provider() -> str | None:
    if ADMOB_SSV_ENABLED:
        return ADMOB
    if ADS_DEMO_ENABLED:
        return DEMO
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _day_start(now: datetime) -> datetime:
    local = now.astimezone(_TZ)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


class AdRewardService:
    @staticmethod
    async def _usage(session: AsyncSession, user_id: int, settings: dict, now: datetime):
        day_start = _day_start(now)
        since = min(day_start, now - timedelta(seconds=settings["ad_cooldown_seconds"]))
        watched, last = await AdRewardRepository.usage(session, user_id, day_start, since)
        next_at = None
        if last and settings["ad_cooldown_seconds"] > 0:
            candidate = last + timedelta(seconds=settings["ad_cooldown_seconds"])
            if candidate > now:
                next_at = candidate
        return watched, next_at

    @staticmethod
    async def status(session: AsyncSession, user_id: int, settings: dict) -> dict:
        provider = active_provider()
        limit = settings["ad_daily_limit"]
        enabled = provider is not None and limit > 0 and settings["ad_reward_points"] > 0
        watched, next_at = (0, None)
        if enabled:
            watched, next_at = await AdRewardService._usage(session, user_id, settings, _now())
        return {
            "enabled": enabled,
            "provider": provider,
            "reward_points": settings["ad_reward_points"],
            "daily_limit": limit,
            "watched_today": watched,
            "remaining_today": max(limit - watched, 0),
            "next_available_at": next_at.isoformat() if next_at else None,
            "watch_seconds": settings["ad_min_watch_seconds"],
        }

    @staticmethod
    def _check_allowance(watched: int, next_at, settings: dict, now: datetime) -> None:
        if watched >= settings["ad_daily_limit"]:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="You've reached today's ad limit. Come back tomorrow.",
            )
        if next_at:
            wait = max(int((next_at - now).total_seconds()), 1)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Next ad is available in {wait} seconds.",
            )

    @staticmethod
    async def start(session: AsyncSession, user_id: int) -> dict:
        provider = active_provider()
        settings = await PointsSettingsService.get_all(session)
        if provider is None or settings["ad_daily_limit"] <= 0 or settings["ad_reward_points"] <= 0:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Ads are not available right now.")
        now = _now()
        watched, next_at = await AdRewardService._usage(session, user_id, settings, now)
        AdRewardService._check_allowance(watched, next_at, settings, now)
        row = await AdRewardRepository.create(session, {
            "user_id": user_id,
            "nonce": secrets.token_urlsafe(24),
            "provider": provider,
            "points": settings["ad_reward_points"],
            "expires_at": now + timedelta(seconds=settings["ad_session_ttl_seconds"]),
        })
        await session.commit()
        return {
            "nonce": row.nonce,
            "provider": provider,
            "reward_points": row.points,
            "watch_seconds": settings["ad_min_watch_seconds"],
            "expires_at": row.expires_at.isoformat(),
        }

    @staticmethod
    async def _reward(session: AsyncSession, ad: AdRewardSessionSchema, provider_txn_id: str | None,
                      enforce_cooldown: bool) -> int | None:
        """Redeem a session once. Returns the new balance, or None if it was already redeemed."""
        settings = await PointsSettingsService.get_all(session)
        now = _now()
        # The user row lock serialises concurrent redemptions so the daily cap holds.
        await PointsRepository.lock_balance(session, ad.user_id)
        watched, next_at = await AdRewardService._usage(session, ad.user_id, settings, now)
        AdRewardService._check_allowance(watched, next_at if enforce_cooldown else None, settings, now)
        if not await AdRewardRepository.claim(session, ad.id, provider_txn_id):
            await session.rollback()
            return None
        balance = await PointsService.credit(
            session, ad.user_id, ad.points, "ad_reward", "ad_session", ad.id, f"ad_reward:{ad.id}",
        )
        await session.commit()
        return balance

    @staticmethod
    async def complete_demo(session: AsyncSession, user_id: int, nonce: str) -> dict:
        if active_provider() != DEMO:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ad rewards are verified by the ad network.")
        ad = await AdRewardRepository.get_by_nonce(session, nonce)
        if not ad or ad.user_id != user_id or ad.provider != DEMO:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ad session not found")
        settings = await PointsSettingsService.get_all(session)
        now = _now()
        if ad.status != "pending":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This ad was already rewarded.")
        if ad.expires_at <= now:
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="This ad expired. Start a new one.")
        # 1s of grace for clock/latency differences between app and server.
        if (now - ad.created_at).total_seconds() < settings["ad_min_watch_seconds"] - 1:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Watch the full ad to earn points.")
        points = ad.points
        balance = await AdRewardService._reward(session, ad, None, enforce_cooldown=True)
        if balance is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This ad was already rewarded.")
        return {"rewarded": True, "points": points, "balance": balance}

    @staticmethod
    async def complete_admob(session: AsyncSession, params: dict) -> str:
        """Handle a signature-verified AdMob SSV callback. Returns an outcome label;
        the HTTP layer always answers 200 so AdMob does not retry handled callbacks."""
        nonce = params.get("custom_data")
        txn_id = params.get("transaction_id")
        if not nonce or not txn_id:
            return "no_session"
        ad = await AdRewardRepository.get_by_nonce(session, nonce)
        if not ad or ad.provider != ADMOB or str(ad.user_id) != str(params.get("user_id")):
            return "unknown_session"
        if ad.status != "pending" or await AdRewardRepository.txn_seen(session, ADMOB, txn_id):
            return "duplicate"
        if ad.expires_at <= _now():
            return "expired"
        try:
            balance = await AdRewardService._reward(session, ad, txn_id, enforce_cooldown=False)
        except HTTPException:
            await session.rollback()
            return "limit_reached"
        return "rewarded" if balance is not None else "duplicate"
