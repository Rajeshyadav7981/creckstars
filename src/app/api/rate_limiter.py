from slowapi import Limiter
from fastapi.responses import JSONResponse
from starlette.requests import Request
from src.app.api.config import REDIS_URL, RATE_LIMIT_DEFAULT, TRUSTED_PROXY_IPS
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _get_real_ip(request: Request) -> str:
    """Client IP for rate limiting. X-Forwarded-For / X-Real-IP are honoured only
    when the direct connection is from a trusted proxy; otherwise the socket IP is
    used so external clients can't spoof their IP to bypass per-IP limits."""
    direct = request.client.host if request.client else "127.0.0.1"
    if direct in TRUSTED_PROXY_IPS:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        real_ip = request.headers.get("x-real-ip")
        if real_ip:
            return real_ip.strip()
    return direct


def _get_user_or_ip(request: Request) -> str:
    """Use authenticated user ID if available, else fall back to IP.
    This prevents all users behind the same NAT/proxy from sharing a single limit."""
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        try:
            from jose import jwt
            from src.app.api.config import SECRET_KEY, ALGORITHM
            token = auth.split(" ")[1]
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            user_id = payload.get("sub")
            if user_id:
                return f"user:{user_id}"
        except Exception:
            pass
    return _get_real_ip(request)


_storage_uri = REDIS_URL if REDIS_URL else "memory://"
_storage_options = {}
if _storage_uri and _storage_uri.startswith("rediss://"):
    # SSL Redis still needs the ssl_cert_reqs hint for slowapi's storage backend,
    # but we no longer issue a synchronous PING at import time — that blocked
    # FastAPI startup whenever Redis was slow to respond. slowapi handles
    # connection failures lazily on first use and falls back gracefully; if
    # Redis is truly down at boot, /health will show it.
    _storage_options = {"ssl_cert_reqs": "none"}

limiter = Limiter(
    key_func=_get_user_or_ip,
    storage_uri=_storage_uri,
    storage_options=_storage_options,
    default_limits=[RATE_LIMIT_DEFAULT],
)


async def rate_limit_exceeded_handler(request, exc):
    retry_after = getattr(exc, "retry_after", 60)
    return JSONResponse(
        status_code=429,
        content={
            "detail": "Too many requests. Please try again later.",
            "retry_after": retry_after,
        },
        headers={"Retry-After": str(retry_after)},
    )
