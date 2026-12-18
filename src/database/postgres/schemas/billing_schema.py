from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, func

from src.database.postgres.db import Base


class PointPackSchema(Base):
    __tablename__ = "point_packs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(40), nullable=False, unique=True)
    name = Column(String(80), nullable=False)
    points = Column(Integer, nullable=False)
    bonus_points = Column(Integer, nullable=False, server_default="0", default=0)
    price_paise = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False, server_default="INR", default="INR")
    tag = Column(String(30), nullable=True)
    is_active = Column(Boolean, nullable=False, server_default="true", default=True)
    sort_order = Column(Integer, nullable=False, server_default="0", default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class SubscriptionPlanSchema(Base):
    __tablename__ = "subscription_plans"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(40), nullable=False, unique=True)
    name = Column(String(80), nullable=False)
    period_days = Column(Integer, nullable=False)
    price_paise = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False, server_default="INR", default="INR")
    bonus_points = Column(Integer, nullable=False, server_default="0", default=0)
    waives_costs = Column(Boolean, nullable=False, server_default="true", default=True)
    tag = Column(String(30), nullable=True)
    is_active = Column(Boolean, nullable=False, server_default="true", default=True)
    sort_order = Column(Integer, nullable=False, server_default="0", default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class PaymentOrderSchema(Base):
    __tablename__ = "payment_orders"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(10), nullable=False)
    item_id = Column(Integer, nullable=False)
    item_code = Column(String(40), nullable=False)
    item_name = Column(String(80), nullable=False)
    points = Column(Integer, nullable=False, server_default="0", default=0)
    period_days = Column(Integer, nullable=True)
    waives_costs = Column(Boolean, nullable=False, server_default="false", default=False)
    amount_paise = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False, server_default="INR", default="INR")
    provider = Column(String(20), nullable=False)
    provider_order_id = Column(String(80), nullable=True)
    provider_payment_id = Column(String(80), nullable=True)
    checkout_token = Column(String(64), nullable=False, unique=True)
    status = Column(String(12), nullable=False, server_default="created", default="created")
    idempotency_key = Column(String(120), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    paid_at = Column(DateTime(timezone=True), nullable=True)
    refunded_at = Column(DateTime(timezone=True), nullable=True)


class UserSubscriptionSchema(Base):
    __tablename__ = "user_subscriptions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    plan_id = Column(Integer, ForeignKey("subscription_plans.id"), nullable=False)
    order_id = Column(Integer, ForeignKey("payment_orders.id", ondelete="SET NULL"), nullable=True, unique=True)
    plan_name = Column(String(80), nullable=False)
    waives_costs = Column(Boolean, nullable=False, server_default="true", default=True)
    status = Column(String(12), nullable=False, server_default="active", default="active")
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
