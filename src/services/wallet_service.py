"""Read model for the wallet screen: everything it shows in one response."""
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api import config
from src.database.postgres.repositories.billing_repository import BillingRepository
from src.services.ad_reward_service import AdRewardService
from src.services.billing_service import BillingService, serialize_subscription
from src.services.points_service import PointsService
from src.services.points_settings_service import PointsSettingsService

_OVERVIEW_TRANSACTIONS = 20


class WalletService:
    @staticmethod
    async def summary(session: AsyncSession, user_id: int) -> dict:
        settings = await PointsSettingsService.get_all(session)
        sub = await BillingRepository.active_subscription(session, user_id, datetime.now(timezone.utc))
        return {
            "enabled": config.POINTS_ENABLED,
            "balance": await PointsService.get_balance(session, user_id),
            "costs": PointsSettingsService.costs(settings),
            "signup_bonus": settings["signup_bonus"],
            "subscription": serialize_subscription(sub),
        }

    @staticmethod
    async def overview(session: AsyncSession, user_id: int) -> dict:
        settings = await PointsSettingsService.get_all(session)
        sub = await BillingRepository.active_subscription(session, user_id, datetime.now(timezone.utc))
        catalog = await BillingService.catalog(session)
        return {
            "enabled": config.POINTS_ENABLED,
            "balance": await PointsService.get_balance(session, user_id),
            "costs": PointsSettingsService.costs(settings),
            "signup_bonus": settings["signup_bonus"],
            "subscription": serialize_subscription(sub),
            "ads": await AdRewardService.status(session, user_id, settings),
            "payments": BillingService.payments_info(),
            "packs": catalog["packs"],
            "plans": catalog["plans"],
            "transactions": await PointsService.transactions(session, user_id, _OVERVIEW_TRANSACTIONS, 0),
        }
