"""Payments API — orders for point packs and plans, hosted checkout, gateway callbacks."""
import html
import json
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.api import config
from src.app.api.config import APP_SCHEME, PAYMENTS_BRAND_NAME, RATE_LIMITS
from src.app.api.rate_limiter import limiter
from src.app.api.routers.models.wallet_model import CreateOrderRequest
from src.database.postgres.db import get_async_db
from src.database.postgres.repositories.billing_repository import BillingRepository
from src.services import payment_gateway as gateway
from src.services.billing_service import BillingService
from src.utils.logger import get_logger
from src.utils.security import get_current_user

logger = get_logger(__name__)

router = APIRouter(prefix="/api/payments", tags=["Payments"])

_MAX_IDEMPOTENCY_KEY_LEN = 120

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0d0d0d;color:#f5f5f5;
display:flex;min-height:100vh;align-items:center;justify-content:center;padding:24px;box-sizing:border-box}}
.card{{max-width:380px;width:100%;background:#161616;border:1px solid #2a2a2a;border-radius:18px;padding:28px;text-align:center}}
h1{{font-size:20px;margin:0 0 8px}}p{{color:#a3a3a3;font-size:15px;line-height:1.5;margin:0 0 20px}}
.btn{{display:inline-block;background:#1e88e5;color:#fff;border:0;border-radius:999px;padding:13px 28px;
font-size:16px;font-weight:700;text-decoration:none;cursor:pointer}}
</style></head><body><div class="card">{body}</div>{script}</body></html>"""


def _page(title: str, body: str, script: str = "", status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(title=html.escape(title), body=body, script=script), status_code=status_code)


def _back_to_app_button(label: str = "Back to the app") -> str:
    return f'<a class="btn" href="{html.escape(APP_SCHEME)}://wallet">{html.escape(label)}</a>'


@router.post("/orders")
@limiter.limit(RATE_LIMITS["wallet_write"])
async def create_order(
    request: Request,
    req: CreateOrderRequest,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    """Start buying a pack or plan. The price and points are taken from the
    catalog on the server and frozen on the order."""
    if not config.POINTS_ENABLED:
        raise HTTPException(status_code=404, detail="Purchases are not available")
    if idempotency_key and len(idempotency_key) > _MAX_IDEMPOTENCY_KEY_LEN:
        raise HTTPException(status_code=400, detail="Idempotency-Key too long")
    order = await BillingService.create_order(session, user.id, req.kind, req.item_id, idempotency_key)
    return BillingService.serialize_order(order, str(request.base_url))


@router.get("/orders/{order_id}")
@limiter.limit(RATE_LIMITS["wallet_read"])
async def get_order(
    request: Request,
    order_id: int,
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    order = await BillingService.get_order(session, user.id, order_id)
    return BillingService.serialize_order(order, str(request.base_url))


@router.post("/orders/{order_id}/demo-confirm")
@limiter.limit(RATE_LIMITS["wallet_write"])
async def confirm_demo_order(
    request: Request,
    order_id: int,
    session: AsyncSession = Depends(get_async_db),
    user=Depends(get_current_user),
):
    """Complete a demo-gateway order (available only while demo payments are on)."""
    order = await BillingService.confirm_demo(session, user.id, order_id)
    return BillingService.serialize_order(order)


@router.get("/checkout/{token}", include_in_schema=False)
async def checkout_page(token: str, request: Request, session: AsyncSession = Depends(get_async_db)):
    """Hosted Razorpay checkout, opened from the app in the browser."""
    order = await BillingRepository.get_order_by_token(session, token)
    if not order or order.provider != gateway.RAZORPAY:
        return _page("Payment", "<h1>Link not valid</h1><p>Start the payment again from the app.</p>", status_code=404)
    if order.status == "paid":
        return _page("Payment", "<h1>Already paid</h1><p>This order is complete.</p>" + _back_to_app_button())
    if order.status != "created":
        return _page("Payment", "<h1>Order closed</h1><p>Start a new payment from the app.</p>" + _back_to_app_button())

    callback_url = f"{BillingService.public_base(str(request.base_url))}/api/payments/razorpay/callback"
    options = BillingService.razorpay_checkout_options(order, callback_url)
    options["name"] = PAYMENTS_BRAND_NAME
    amount = f"₹{order.amount_paise / 100:,.2f}".replace(".00", "")
    body = (
        f"<h1>{html.escape(order.item_name)}</h1><p>Pay {html.escape(amount)} securely with UPI, card or netbanking.</p>"
        '<button class="btn" id="pay">Pay now</button>'
    )
    # json.dumps output is embedded in a <script>; escape "<" so no value can close the tag.
    options_json = json.dumps(options).replace("<", "\\u003c")
    script = (
        '<script src="https://checkout.razorpay.com/v1/checkout.js"></script>'
        f"<script>var rzp=new Razorpay({options_json});"
        "document.getElementById('pay').onclick=function(){rzp.open();};rzp.open();</script>"
    )
    return _page("Pay", body, script)


@router.post("/razorpay/callback", include_in_schema=False)
async def razorpay_callback(request: Request, session: AsyncSession = Depends(get_async_db)):
    """Razorpay redirects the browser here after checkout with a signed result."""
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "ignore")).items()}
    payment_id = form.get("razorpay_payment_id")
    provider_order_id = form.get("razorpay_order_id")
    signature = form.get("razorpay_signature")
    if not (payment_id and provider_order_id and signature):
        reason = form.get("error[description]") or "The payment was not completed."
        return _page(
            "Payment failed",
            f"<h1>Payment not completed</h1><p>{html.escape(reason)}</p>" + _back_to_app_button(),
        )
    try:
        order = await BillingService.confirm_razorpay(session, provider_order_id, payment_id, signature)
    except HTTPException as e:
        logger.warning(f"Razorpay callback rejected for {provider_order_id}: {e.detail}")
        return _page(
            "Payment",
            "<h1>We could not confirm this payment</h1>"
            "<p>If money was deducted it will be credited shortly or refunded automatically.</p>"
            + _back_to_app_button(),
            status_code=400,
        )
    what = f"{order.points} points added" if order.kind == "pack" else f"{html.escape(order.item_name)} is active"
    return _page("Payment successful", f"<h1>Payment successful</h1><p>{what}.</p>" + _back_to_app_button())


@router.post("/razorpay/webhook", include_in_schema=False)
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(None),
    session: AsyncSession = Depends(get_async_db),
):
    """Server-to-server confirmation — the safety net when the app or browser
    never returns from checkout."""
    body = await request.body()
    if not gateway.RazorpayGateway.verify_webhook(body, x_razorpay_signature or ""):
        raise HTTPException(status_code=400, detail="Invalid signature")
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid payload")
    outcome = await BillingService.handle_razorpay_webhook(session, event)
    logger.info(f"Razorpay webhook {event.get('event')}: {outcome}")
    return {"status": outcome}
