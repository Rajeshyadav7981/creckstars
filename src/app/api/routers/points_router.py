"""Points wallet API — balance, ledger history and rewarded ads."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api import config
from src.app.api.config import RATE_LIMITS
from src.app.api.rate_limiter import limiter
from src.database.postgres.db import get_async_db
from src.services import admob_verifier
from src.services.ad_reward_service import ADMOB, AdRewardService, active_provider
from src.services.points_service import PointsService
from src.services.wallet_service import WalletService
from src.utils.logger import get_logger
from src.utils.security import get_current_user

logger = get_logger(__name__)

router = APIRouter(prefix="/api/points", tags=["Points"])


@router.get("")
async def get_points(session: AsyncSession = Depends(get_async_db), user=Depends(get_current_user)):
    """Balance, action costs and active plan — the light call behind the points chip."""
    return await WalletService.summary(session, user.id)


@router.get("/overview")
@limiter.limit(RATE_LIMITS["wallet_read"])
async def get_overview(
    request: Request,
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    """Everything the wallet screen shows, in one round trip."""
    return await WalletService.overview(session, user.id)


@router.get("/transactions")
async def get_transactions(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    return await PointsService.transactions(session, user.id, limit, offset)


@router.post("/ads/sessions")
@limiter.limit(RATE_LIMITS["wallet_write"])
async def start_ad_session(
    request: Request,
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    """Open a one-time rewarded-ad session. The reward is granted server-side
    when the session is redeemed, never from a client-supplied amount."""
    if not config.POINTS_ENABLED:
        raise HTTPException(status_code=404, detail="Rewarded ads are not available")
    return await AdRewardService.start(session, user.id)


@router.post("/ads/sessions/{nonce}/complete")
@limiter.limit(RATE_LIMITS["wallet_write"])
async def complete_demo_ad(
    request: Request,
    nonce: str,
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    """Redeem a demo ad session (only while no ad network is configured)."""
    return await AdRewardService.complete_demo(session, user.id, nonce)


@router.get("/ads/admob/ssv", include_in_schema=False)
async def admob_ssv_callback(request: Request, session: AsyncSession = Depends(get_async_db)):
    """AdMob server-side verification callback (called by Google, not the app)."""
    if active_provider() != ADMOB:
        raise HTTPException(status_code=404, detail="Not found")
    params = await admob_verifier.verify_callback(request.scope.get("query_string", b""))
    if params is None:
        raise HTTPException(status_code=400, detail="Invalid signature")
    outcome = await AdRewardService.complete_admob(session, params)
    logger.info(f"AdMob SSV {params.get('transaction_id')}: {outcome}")
    return Response(status_code=200)
