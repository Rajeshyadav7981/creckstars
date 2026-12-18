"""Admin API for the wallet — settings, catalog, manual adjustments, orders."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api.config import ADMIN_USER_IDS
from src.app.api.routers.models.wallet_model import (
    AdjustPointsRequest, PackCreateRequest, PackUpdateRequest, PlanCreateRequest,
    PlanUpdateRequest, UpdateSettingsRequest,
)
from src.database.postgres.db import get_async_db
from src.database.postgres.repositories.billing_repository import BillingRepository
from src.database.postgres.repositories.points_repository import PointsRepository
from src.services.billing_service import BillingService, serialize_pack, serialize_plan
from src.services.points_service import PointsService
from src.services.points_settings_service import PointsSettingsService
from src.services.wallet_service import WalletService
from src.utils.security import get_current_user


async def require_admin(user=Depends(get_current_user)):
    if user.id not in ADMIN_USER_IDS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized")
    return user


router = APIRouter(prefix="/api/admin/wallet", tags=["Admin · Wallet"], dependencies=[Depends(require_admin)])

_SERIALIZERS = {"pack": serialize_pack, "plan": serialize_plan}


@router.get("/settings")
async def list_settings(session: AsyncSession = Depends(get_async_db)):
    rows = await PointsRepository.list_settings(session)
    return [
        {"key": r.key, "value": r.value, "description": r.description,
         "updated_at": r.updated_at.isoformat() if r.updated_at else None}
        for r in rows
    ]


@router.put("/settings")
async def update_settings(
    req: UpdateSettingsRequest,
    session: AsyncSession = Depends(get_async_db),
    admin=Depends(require_admin),
):
    values = req.model_dump(exclude_none=True)
    if not values:
        raise HTTPException(status_code=400, detail="Nothing to update")
    return await PointsSettingsService.update(session, values, admin.id)


async def _create_item(session: AsyncSession, kind: str, data: dict) -> dict:
    try:
        item = await BillingRepository.create_item(session, kind, data)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="That code is already in use")
    await BillingService.invalidate_catalog()
    return _SERIALIZERS[kind](item)


async def _update_item(session: AsyncSession, kind: str, item_id: int, data: dict) -> dict:
    data = {k: v for k, v in data.items() if v is not None or k == "tag"}
    if not data:
        raise HTTPException(status_code=400, detail="Nothing to update")
    item = await BillingRepository.update_item(session, kind, item_id, data)
    if not item:
        raise HTTPException(status_code=404, detail="Not found")
    await session.commit()
    await BillingService.invalidate_catalog()
    return _SERIALIZERS[kind](item)


@router.get("/packs")
async def list_packs(session: AsyncSession = Depends(get_async_db)):
    return [serialize_pack(p) for p in await BillingRepository.list_items(session, "pack", active_only=False)]


@router.post("/packs", status_code=201)
async def create_pack(req: PackCreateRequest, session: AsyncSession = Depends(get_async_db)):
    return await _create_item(session, "pack", req.model_dump())


@router.put("/packs/{pack_id}")
async def update_pack(pack_id: int, req: PackUpdateRequest, session: AsyncSession = Depends(get_async_db)):
    return await _update_item(session, "pack", pack_id, req.model_dump(exclude_unset=True))


@router.get("/plans")
async def list_plans(session: AsyncSession = Depends(get_async_db)):
    return [serialize_plan(p) for p in await BillingRepository.list_items(session, "plan", active_only=False)]


@router.post("/plans", status_code=201)
async def create_plan(req: PlanCreateRequest, session: AsyncSession = Depends(get_async_db)):
    return await _create_item(session, "plan", req.model_dump())


@router.put("/plans/{plan_id}")
async def update_plan(plan_id: int, req: PlanUpdateRequest, session: AsyncSession = Depends(get_async_db)):
    return await _update_item(session, "plan", plan_id, req.model_dump(exclude_unset=True))


@router.get("/users/{user_id}")
async def get_user_wallet(user_id: int, session: AsyncSession = Depends(get_async_db)):
    if await PointsRepository.get_balance(session, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    summary = await WalletService.summary(session, user_id)
    summary["transactions"] = await PointsService.transactions(session, user_id, 50, 0)
    return summary


@router.post("/users/{user_id}/adjust")
async def adjust_points(
    user_id: int,
    req: AdjustPointsRequest,
    session: AsyncSession = Depends(get_async_db),
    admin=Depends(require_admin),
):
    """Grant (positive) or remove (negative) points by hand; always ledgered with a note."""
    if req.delta == 0:
        raise HTTPException(status_code=400, detail="Delta must not be zero")
    meta = {"note": req.note, "admin_id": admin.id}
    if req.delta > 0:
        balance = await PointsService.credit(session, user_id, req.delta, "admin_adjust", meta=meta)
    else:
        balance = await PointsService.charge(session, user_id, -req.delta, "admin_adjust", meta=meta)
    await session.commit()
    return {"user_id": user_id, "balance": balance}


@router.get("/orders")
async def list_orders(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    order_status: str | None = Query(None, alias="status", pattern="^(created|paid|failed|refunded)$"),
    user_id: int | None = Query(None, gt=0),
    session: AsyncSession = Depends(get_async_db),
):
    orders = await BillingRepository.list_orders(session, limit, offset, order_status, user_id)
    summary = await BillingRepository.revenue_summary(session)
    return {
        "revenue": [{"kind": r.kind, "orders": r.orders, "amount_paise": int(r.amount_paise)} for r in summary],
        "orders": [{**BillingService.serialize_order(o), "user_id": o.user_id,
                    "provider_payment_id": o.provider_payment_id} for o in orders],
    }


@router.post("/orders/{order_id}/refund")
async def refund_order(order_id: int, session: AsyncSession = Depends(get_async_db)):
    """Reverse a paid order in the wallet (points taken back, plan ended). The
    money refund itself is issued from the payment gateway dashboard."""
    order = await BillingService.admin_refund(session, order_id)
    return BillingService.serialize_order(order)


@router.get("/reconcile")
async def reconcile(limit: int = Query(100, ge=1, le=1000), session: AsyncSession = Depends(get_async_db)):
    """Users whose balance does not equal the sum of their ledger. Should be empty."""
    rows = await PointsRepository.reconcile(session, limit)
    return {
        "mismatches": [
            {"user_id": r.user_id, "balance": r.balance, "ledger_total": int(r.ledger_total)} for r in rows
        ]
    }
