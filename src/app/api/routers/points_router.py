"""Points wallet API — balance, costs and ledger history."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.postgres.db import get_async_db
from src.utils.security import get_current_user
from src.services.points_service import PointsService
from src.app.api.config import (
    POINTS_COST_MATCH, POINTS_COST_TOURNAMENT,
    POINTS_COST_SCHEDULED_MATCH, POINTS_SIGNUP_BONUS,
)

router = APIRouter(prefix="/api/points", tags=["Points"])


@router.get("")
async def get_points(session: AsyncSession = Depends(get_async_db), user=Depends(get_current_user)):
    """Current balance + what each action costs (for the wallet screen)."""
    return {
        "balance": await PointsService.get_balance(session, user.id),
        "costs": {
            "match": POINTS_COST_MATCH,
            "tournament": POINTS_COST_TOURNAMENT,
            "scheduled_match": POINTS_COST_SCHEDULED_MATCH,
        },
        "signup_bonus": POINTS_SIGNUP_BONUS,
    }


@router.get("/transactions")
async def get_transactions(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    return await PointsService.transactions(session, user.id, limit, offset)
