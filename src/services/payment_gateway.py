"""Payment gateways. Razorpay is used once its keys are configured; the demo
gateway (no money moves) stands in until then when PAYMENTS_DEMO_ENABLED is on."""
import hashlib
import hmac
import secrets

from fastapi import HTTPException, status

from src.app.api.config import (
    PAYMENTS_DEMO_ENABLED, RAZORPAY_API_BASE, RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET,
    RAZORPAY_WEBHOOK_SECRET,
)
from src.utils.http_client import get_http_client
from src.utils.logger import get_logger

logger = get_logger(__name__)

RAZORPAY = "razorpay"
DEMO = "demo"


def active_provider() -> str | None:
    if RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET:
        return RAZORPAY
    if PAYMENTS_DEMO_ENABLED:
        return DEMO
    return None


def _hmac_matches(secret: str, message: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


class RazorpayGateway:
    @staticmethod
    async def create_order(amount_paise: int, currency: str, receipt: str, notes: dict) -> str:
        try:
            resp = await get_http_client().post(
                f"{RAZORPAY_API_BASE}/orders",
                auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET),
                json={"amount": amount_paise, "currency": currency, "receipt": receipt, "notes": notes},
            )
        except Exception as e:
            logger.error(f"Razorpay order request failed: {e}")
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Payment service is unreachable. Try again.")
        if resp.status_code >= 400:
            logger.error(f"Razorpay order rejected: {resp.status_code} {resp.text[:300]}")
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not start the payment. Try again.")
        return resp.json()["id"]

    @staticmethod
    def verify_payment(provider_order_id: str, payment_id: str, signature: str) -> bool:
        return _hmac_matches(RAZORPAY_KEY_SECRET, f"{provider_order_id}|{payment_id}".encode(), signature)

    @staticmethod
    def verify_webhook(body: bytes, signature: str) -> bool:
        return _hmac_matches(RAZORPAY_WEBHOOK_SECRET, body, signature)


class DemoGateway:
    @staticmethod
    def create_order() -> str:
        return f"demo_order_{secrets.token_hex(8)}"
