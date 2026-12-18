from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.postgres.schemas.billing_schema import (
    PaymentOrderSchema, PointPackSchema, SubscriptionPlanSchema, UserSubscriptionSchema,
)

_CATALOG_MODELS = {"pack": PointPackSchema, "plan": SubscriptionPlanSchema}


class BillingRepository:
    @staticmethod
    async def list_items(session: AsyncSession, kind: str, active_only: bool = True):
        model = _CATALOG_MODELS[kind]
        stmt = select(model).order_by(model.sort_order, model.id)
        if active_only:
            stmt = stmt.where(model.is_active.is_(True))
        result = await session.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def get_item(session: AsyncSession, kind: str, item_id: int):
        return await session.get(_CATALOG_MODELS[kind], item_id)

    @staticmethod
    async def create_item(session: AsyncSession, kind: str, data: dict):
        item = _CATALOG_MODELS[kind](**data)
        session.add(item)
        await session.flush()
        return item

    @staticmethod
    async def update_item(session: AsyncSession, kind: str, item_id: int, data: dict):
        model = _CATALOG_MODELS[kind]
        result = await session.execute(
            update(model).where(model.id == item_id).values(**data, updated_at=func.now()).returning(model)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def create_order(session: AsyncSession, data: dict) -> PaymentOrderSchema:
        order = PaymentOrderSchema(**data)
        session.add(order)
        await session.flush()
        return order

    @staticmethod
    async def get_order(session: AsyncSession, order_id: int) -> PaymentOrderSchema | None:
        return await session.get(PaymentOrderSchema, order_id)

    @staticmethod
    async def get_order_by_token(session: AsyncSession, token: str) -> PaymentOrderSchema | None:
        result = await session.execute(
            select(PaymentOrderSchema).where(PaymentOrderSchema.checkout_token == token)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def find_order_by_idempotency_key(session: AsyncSession, user_id: int, key: str):
        result = await session.execute(
            select(PaymentOrderSchema).where(
                PaymentOrderSchema.user_id == user_id,
                PaymentOrderSchema.idempotency_key == key,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def lock_order(session: AsyncSession, order_id: int) -> PaymentOrderSchema | None:
        result = await session.execute(
            select(PaymentOrderSchema)
            .where(PaymentOrderSchema.id == order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def lock_order_by_provider_ref(session: AsyncSession, provider: str, provider_order_id: str):
        result = await session.execute(
            select(PaymentOrderSchema)
            .where(
                PaymentOrderSchema.provider == provider,
                PaymentOrderSchema.provider_order_id == provider_order_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def list_orders(session: AsyncSession, limit: int, offset: int, status: str | None = None,
                          user_id: int | None = None):
        stmt = select(PaymentOrderSchema).order_by(PaymentOrderSchema.id.desc()).limit(limit).offset(offset)
        if status:
            stmt = stmt.where(PaymentOrderSchema.status == status)
        if user_id:
            stmt = stmt.where(PaymentOrderSchema.user_id == user_id)
        result = await session.execute(stmt)
        return result.scalars().all()

    @staticmethod
    async def revenue_summary(session: AsyncSession):
        o = PaymentOrderSchema
        result = await session.execute(
            select(
                o.kind,
                func.count().label("orders"),
                func.coalesce(func.sum(o.amount_paise), 0).label("amount_paise"),
            )
            .where(o.status == "paid")
            .group_by(o.kind)
        )
        return result.all()

    @staticmethod
    async def active_subscription(session: AsyncSession, user_id: int, now: datetime):
        """The subscription covering `now`, if any."""
        s = UserSubscriptionSchema
        result = await session.execute(
            select(s.id, s.plan_id, s.plan_name, s.waives_costs, s.starts_at, s.ends_at)
            .where(s.user_id == user_id, s.status == "active", s.starts_at <= now, s.ends_at > now)
            .order_by(s.ends_at.desc())
            .limit(1)
        )
        return result.first()

    @staticmethod
    async def latest_active_end(session: AsyncSession, user_id: int, now: datetime) -> datetime | None:
        s = UserSubscriptionSchema
        result = await session.execute(
            select(func.max(s.ends_at)).where(s.user_id == user_id, s.status == "active", s.ends_at > now)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def create_subscription(session: AsyncSession, data: dict) -> UserSubscriptionSchema:
        sub = UserSubscriptionSchema(**data)
        session.add(sub)
        await session.flush()
        return sub

    @staticmethod
    async def cancel_subscription_for_order(session: AsyncSession, order_id: int) -> None:
        await session.execute(
            update(UserSubscriptionSchema)
            .where(UserSubscriptionSchema.order_id == order_id, UserSubscriptionSchema.status == "active")
            .values(status="cancelled")
        )
