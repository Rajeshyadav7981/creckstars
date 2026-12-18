"""Buying point packs and plans: catalog, order creation, fulfilment, reversal.

Points are only ever granted by `_fulfil`, which runs under a row lock on the
order, so a payment that is confirmed twice (app callback + webhook, retries) is
credited once.
"""
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api.config import PAYMENTS_DEMO_ENABLED, PUBLIC_BASE_URL, RAZORPAY_KEY_ID, SHARE_BASE_URL
from src.database.postgres.repositories.billing_repository import BillingRepository
from src.database.postgres.repositories.points_repository import PointsRepository
from src.database.postgres.schemas.billing_schema import PaymentOrderSchema
from src.services import payment_gateway as gateway
from src.services.points_service import PointsService
from src.utils.cache import cached, invalidate
from src.utils.logger import get_logger

logger = get_logger(__name__)

_CATALOG_CACHE_KEY = "wallet:catalog"
_CATALOG_CACHE_TTL = 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_pack(p) -> dict:
    return {
        "id": p.id, "code": p.code, "name": p.name, "points": p.points,
        "bonus_points": p.bonus_points, "total_points": p.points + p.bonus_points,
        "price_paise": p.price_paise, "currency": p.currency, "tag": p.tag,
        "is_active": p.is_active, "sort_order": p.sort_order,
    }


def serialize_plan(p) -> dict:
    return {
        "id": p.id, "code": p.code, "name": p.name, "period_days": p.period_days,
        "price_paise": p.price_paise, "currency": p.currency, "bonus_points": p.bonus_points,
        "waives_costs": p.waives_costs, "tag": p.tag,
        "is_active": p.is_active, "sort_order": p.sort_order,
    }


def serialize_subscription(sub) -> dict | None:
    if not sub:
        return None
    return {
        "plan_id": sub.plan_id, "plan_name": sub.plan_name, "waives_costs": sub.waives_costs,
        "starts_at": sub.starts_at.isoformat(), "ends_at": sub.ends_at.isoformat(),
    }


class BillingService:
    @staticmethod
    async def catalog(session: AsyncSession) -> dict:
        async def _load():
            packs = await BillingRepository.list_items(session, "pack")
            plans = await BillingRepository.list_items(session, "plan")
            return {
                "packs": [serialize_pack(p) for p in packs],
                "plans": [serialize_plan(p) for p in plans],
            }
        return await cached(_CATALOG_CACHE_KEY, _CATALOG_CACHE_TTL, _load)

    @staticmethod
    async def invalidate_catalog() -> None:
        await invalidate(_CATALOG_CACHE_KEY)

    @staticmethod
    def payments_info() -> dict:
        provider = gateway.active_provider()
        return {"enabled": provider is not None, "provider": provider}

    @staticmethod
    def public_base(request_base_url: str) -> str:
        """Externally reachable origin — behind a proxy the request URL is the internal one."""
        return PUBLIC_BASE_URL or SHARE_BASE_URL.rstrip("/") or request_base_url.rstrip("/")

    @staticmethod
    def _checkout_url(order: PaymentOrderSchema, base_url: str) -> str | None:
        if order.provider != gateway.RAZORPAY:
            return None
        return f"{BillingService.public_base(base_url)}/api/payments/checkout/{order.checkout_token}"

    @staticmethod
    def serialize_order(order: PaymentOrderSchema, base_url: str = "") -> dict:
        return {
            "id": order.id, "kind": order.kind, "item_name": order.item_name,
            "points": order.points, "period_days": order.period_days,
            "amount_paise": order.amount_paise, "currency": order.currency,
            "status": order.status, "provider": order.provider,
            "checkout_url": BillingService._checkout_url(order, base_url) if order.status == "created" else None,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        }

    @staticmethod
    async def create_order(session: AsyncSession, user_id: int, kind: str, item_id: int,
                           idempotency_key: str | None) -> PaymentOrderSchema:
        provider = gateway.active_provider()
        if provider is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Payments are not available yet.")
        if idempotency_key:
            existing = await BillingRepository.find_order_by_idempotency_key(session, user_id, idempotency_key)
            if existing:
                return existing
        item = await BillingRepository.get_item(session, kind, item_id)
        if not item or not item.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This item is no longer available.")

        is_plan = kind == "plan"
        data = {
            "user_id": user_id, "kind": kind, "item_id": item.id, "item_code": item.code,
            "item_name": item.name,
            "points": item.bonus_points if is_plan else item.points + item.bonus_points,
            "period_days": item.period_days if is_plan else None,
            "waives_costs": item.waives_costs if is_plan else False,
            "amount_paise": item.price_paise, "currency": item.currency,
            "provider": provider, "checkout_token": secrets.token_urlsafe(32),
            "idempotency_key": idempotency_key,
        }
        # Release the DB connection before the network round trip to the gateway.
        await session.commit()
        if provider == gateway.RAZORPAY:
            data["provider_order_id"] = await gateway.RazorpayGateway.create_order(
                data["amount_paise"], data["currency"],
                receipt=f"crx_{user_id}_{data['checkout_token'][:16]}",
                notes={"user_id": str(user_id), "kind": kind, "item": data["item_code"]},
            )
        else:
            data["provider_order_id"] = gateway.DemoGateway.create_order()
        try:
            order = await BillingRepository.create_order(session, data)
            await session.commit()
        except IntegrityError:
            await session.rollback()
            order = await BillingRepository.find_order_by_idempotency_key(session, user_id, idempotency_key or "")
            if not order:
                raise
        return order

    @staticmethod
    async def get_order(session: AsyncSession, user_id: int, order_id: int) -> PaymentOrderSchema:
        order = await BillingRepository.get_order(session, order_id)
        if not order or order.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        return order

    @staticmethod
    async def _fulfil(session: AsyncSession, order: PaymentOrderSchema, provider_payment_id: str) -> PaymentOrderSchema:
        """Grant what a (locked) order paid for. Safe to call again for a paid order."""
        if order.status == "paid":
            return order
        if order.status != "created":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Order is {order.status}.")
        now = _now()
        # Serialise per user so stacked plan periods and balances stay consistent.
        await PointsRepository.lock_balance(session, order.user_id)
        order.status = "paid"
        order.paid_at = now
        order.provider_payment_id = provider_payment_id
        try:
            if order.kind == "plan":
                current_end = await BillingRepository.latest_active_end(session, order.user_id, now)
                starts_at = current_end or now
                await BillingRepository.create_subscription(session, {
                    "user_id": order.user_id, "plan_id": order.item_id, "order_id": order.id,
                    "plan_name": order.item_name, "waives_costs": order.waives_costs,
                    "starts_at": starts_at, "ends_at": starts_at + timedelta(days=order.period_days),
                })
                await PointsService.credit(
                    session, order.user_id, order.points, "plan_bonus", "payment_order", order.id,
                    f"plan_bonus:{order.id}",
                )
            else:
                await PointsService.credit(
                    session, order.user_id, order.points, "purchase", "payment_order", order.id,
                    f"purchase:{order.id}",
                )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This payment was already used.")
        logger.info(f"Order {order.id} fulfilled for user {order.user_id} ({order.kind}:{order.item_code})")
        return order

    @staticmethod
    async def confirm_demo(session: AsyncSession, user_id: int, order_id: int) -> PaymentOrderSchema:
        if not PAYMENTS_DEMO_ENABLED:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Demo payments are disabled.")
        order = await BillingRepository.lock_order(session, order_id)
        if not order or order.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        if order.provider != gateway.DEMO:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This order needs a real payment.")
        return await BillingService._fulfil(session, order, f"demo_pay_{order.id}")

    @staticmethod
    async def confirm_razorpay(session: AsyncSession, provider_order_id: str, payment_id: str,
                               signature: str) -> PaymentOrderSchema:
        if not gateway.RazorpayGateway.verify_payment(provider_order_id, payment_id, signature):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payment verification failed.")
        order = await BillingRepository.lock_order_by_provider_ref(session, gateway.RAZORPAY, provider_order_id)
        if not order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        return await BillingService._fulfil(session, order, payment_id)

    @staticmethod
    async def handle_razorpay_webhook(session: AsyncSession, event: dict) -> str:
        """Process a signature-verified Razorpay webhook. Returns a short outcome label."""
        name = event.get("event", "")
        payment = ((event.get("payload") or {}).get("payment") or {}).get("entity") or {}
        provider_order_id = payment.get("order_id")
        if not provider_order_id:
            return "ignored"
        order = await BillingRepository.lock_order_by_provider_ref(session, gateway.RAZORPAY, provider_order_id)
        if not order:
            return "unknown_order"
        if name in ("payment.captured", "order.paid"):
            if int(payment.get("amount") or 0) != order.amount_paise:
                logger.error(f"Webhook amount mismatch for order {order.id}: {payment.get('amount')}")
                return "amount_mismatch"
            await BillingService._fulfil(session, order, payment.get("id"))
            return "fulfilled"
        if name in ("payment.refunded", "refund.processed"):
            if int(payment.get("amount_refunded") or 0) < order.amount_paise:
                return "partial_refund_ignored"
            await BillingService._reverse(session, order)
            return "reversed"
        return "ignored"

    @staticmethod
    async def _reverse(session: AsyncSession, order: PaymentOrderSchema) -> PaymentOrderSchema:
        """Undo a (locked) paid order: take the points back and end its plan."""
        if order.status == "refunded":
            return order
        if order.status != "paid":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Order is {order.status}.")
        order.status = "refunded"
        order.refunded_at = _now()
        if order.kind == "plan":
            await BillingRepository.cancel_subscription_for_order(session, order.id)
        if order.points:
            await PointsService.claw_back(
                session, order.user_id, order.points, "purchase_refund", "payment_order", order.id,
                f"purchase_refund:{order.id}",
            )
        await session.commit()
        logger.info(f"Order {order.id} reversed for user {order.user_id}")
        return order

    @staticmethod
    async def admin_refund(session: AsyncSession, order_id: int) -> PaymentOrderSchema:
        order = await BillingRepository.lock_order(session, order_id)
        if not order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        return await BillingService._reverse(session, order)

    @staticmethod
    def razorpay_checkout_options(order: PaymentOrderSchema, callback_url: str) -> dict:
        return {
            "key": RAZORPAY_KEY_ID,
            "order_id": order.provider_order_id,
            "amount": order.amount_paise,
            "currency": order.currency,
            "description": order.item_name,
            "callback_url": callback_url,
            "redirect": True,
        }
