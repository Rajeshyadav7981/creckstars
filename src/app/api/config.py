import os
from dotenv import load_dotenv

# Load .env file from backend root (works for local dev; in production, env vars are set directly)
_env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), ".env")
load_dotenv(_env_path)


def _env(key: str, default: str = "") -> str:
    return os.getenv(key, default)


def _env_int(key: str, default: int = 0) -> int:
    return int(os.getenv(key, str(default)))


ENVIRONMENT = _env("ENVIRONMENT", "development")

DB_HOST = _env("DB_HOST")
DB_PORT = _env("DB_PORT")
DB_USER = _env("DB_USER")
DB_PASSWORD = _env("DB_PASSWORD")
DB_NAME = _env("DB_NAME")
DATABASE_URL = f"postgresql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
ASYNC_DATABASE_URL = f"postgresql+asyncpg://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

REDIS_URL = _env("REDIS_URL")

SECRET_KEY = _env("SECRET_KEY")
ALGORITHM = _env("ALGORITHM", "HS256")

ADMIN_USER_IDS = {
    int(x) for x in _env("ADMIN_USER_IDS", "").replace(" ", "").split(",") if x.isdigit()
}

# ── Points wallet ──
# Live values are stored in the points_settings table (editable through the admin
# API). These env values are only the fallback used when a key is missing there.
POINTS_SIGNUP_BONUS = _env_int("POINTS_SIGNUP_BONUS", 500)
POINTS_COST_MATCH = _env_int("POINTS_COST_MATCH", 10)
POINTS_COST_TOURNAMENT = _env_int("POINTS_COST_TOURNAMENT", 100)
POINTS_COST_SCHEDULED_MATCH = _env_int("POINTS_COST_SCHEDULED_MATCH", 5)
WALLET_TIMEZONE = _env("WALLET_TIMEZONE", "Asia/Kolkata")

_IS_PRODUCTION = ENVIRONMENT.lower() in ("production", "prod")
_demo_default = "false" if _IS_PRODUCTION else "true"


def _env_bool(key: str, default: str = "false") -> bool:
    return _env(key, default).lower() in ("1", "true", "yes", "on")


# ── Payments: Razorpay goes live as soon as its keys are set. Until then the
# demo gateway (no money moves) is used when PAYMENTS_DEMO_ENABLED is on. ──
RAZORPAY_KEY_ID = _env("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = _env("RAZORPAY_KEY_SECRET")
RAZORPAY_WEBHOOK_SECRET = _env("RAZORPAY_WEBHOOK_SECRET")
RAZORPAY_API_BASE = _env("RAZORPAY_API_BASE", "https://api.razorpay.com/v1").rstrip("/")
PAYMENTS_DEMO_ENABLED = _env_bool("PAYMENTS_DEMO_ENABLED", _demo_default)
POINTS_ENABLED = _env_bool("POINTS_ENABLED", "false")
PAYMENTS_BRAND_NAME = _env("PAYMENTS_BRAND_NAME", "CRIXONE")
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL").rstrip("/")

# ── Rewarded ads: AdMob server-side verification when enabled, else the demo
# ad (a timed in-app placeholder) when ADS_DEMO_ENABLED is on. ──
ADMOB_SSV_ENABLED = _env_bool("ADMOB_SSV_ENABLED")
ADMOB_SSV_KEYS_URL = _env("ADMOB_SSV_KEYS_URL", "https://www.gstatic.com/admob/reward/verifier-keys.json")
ADS_DEMO_ENABLED = _env_bool("ADS_DEMO_ENABLED", _demo_default)

ACCESS_TOKEN_EXPIRE_MINUTES = _env_int("ACCESS_TOKEN_EXPIRE_MINUTES", 15)
REFRESH_TOKEN_EXPIRE_MINUTES = _env_int("REFRESH_TOKEN_EXPIRE_MINUTES", 10080)

OTP_EXPIRE_MINUTES = _env_int("OTP_EXPIRE_MINUTES", 5)
OTP_MAX_ATTEMPTS = _env_int("OTP_MAX_ATTEMPTS", 5)        # lockout after N wrong guesses
OTP_LOCKOUT_MINUTES = _env_int("OTP_LOCKOUT_MINUTES", 15)
# OTP delivery: Message Central VerifyNow (https://cpaas.messagecentral.com) —
# managed verification API, no DLT, provider owns the code + template.
# customerId + password come from the Message Central dashboard.
MC_BASE_URL = _env("MC_BASE_URL", "https://cpaas.messagecentral.com").rstrip("/")
MC_CUSTOMER_ID = _env("MC_CUSTOMER_ID")
MC_PASSWORD = _env("MC_PASSWORD")          # plain password; we base64-encode for the token call
MC_COUNTRY_CODE = _env("MC_COUNTRY_CODE", "91")
MC_FLOW_TYPE = _env("MC_FLOW_TYPE", "SMS").strip().upper()  # SMS | WHATSAPP

# ── Image storage (local VM disk; served by the /uploads StaticFiles mount) ──
UPLOADS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "uploads")

# Temporary dev-mode switch: while DLT approval for SMS OTP is pending, accept
# any 6-digit numeric code as valid. Defaults ON for non-production so the
# login/register/reset flows work end-to-end without real SMS delivery. Set
# OTP_BYPASS_ENABLED=false in production env once real OTP delivery is live.
_otp_bypass_default = "false" if ENVIRONMENT.lower() in ("production", "prod") else "true"
OTP_BYPASS_ENABLED = _env("OTP_BYPASS_ENABLED", _otp_bypass_default).lower() in ("1", "true", "yes", "on")

CORS_ORIGINS = _env("CORS_ORIGINS", "*")

# Forwarding headers are trusted only from these proxy IPs (else the socket IP
# is used) so clients can't spoof X-Forwarded-For to dodge per-IP rate limits.
TRUSTED_PROXY_IPS = {
    ip for ip in _env("TRUSTED_PROXY_IPS", "127.0.0.1,::1").replace(" ", "").split(",") if ip
}

APP_SCHEME = _env("APP_SCHEME", "crixone")
APP_PACKAGE_NAME = _env("APP_PACKAGE_NAME", "com.crixone.app")
APP_DOWNLOAD_URL = _env("APP_DOWNLOAD_URL")
SHARE_BASE_URL = _env("SHARE_BASE_URL")
WEB_APP_URL = _env("WEB_APP_URL").rstrip("/")
GOOGLE_SITE_VERIFICATION = [t.strip() for t in _env("GOOGLE_SITE_VERIFICATION").split(",") if t.strip()]
APP_SHA256_FINGERPRINT = _env("APP_SHA256_FINGERPRINT")


def get_store_url() -> str:
    if APP_DOWNLOAD_URL:
        return APP_DOWNLOAD_URL
    return f"https://play.google.com/store/apps/details?id={APP_PACKAGE_NAME}"

# Version info is read from backend/releases/version.json at runtime (no restart needed).
# If version.json doesn't exist, these env vars are used as fallback.
APK_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "releases")
_VERSION_JSON = os.path.join(APK_DIR, "version.json")
APP_LATEST_VERSION = _env("APP_LATEST_VERSION", "1.0.0")
APP_LATEST_VERSION_CODE = _env_int("APP_LATEST_VERSION_CODE", 1)
APP_MIN_VERSION = _env("APP_MIN_VERSION", "1.0.0")
APP_RELEASE_NOTES = _env("APP_RELEASE_NOTES", "Bug fixes and performance improvements")


def get_app_version_info() -> dict:
    """Read version info from releases/version.json (live — no restart needed)."""
    import json
    try:
        with open(_VERSION_JSON, "r") as f:
            data = json.load(f)
        return {
            "latest_version": data.get("latest_version", APP_LATEST_VERSION),
            "latest_version_code": data.get("latest_version_code", APP_LATEST_VERSION_CODE),
            "min_version": data.get("min_version", APP_MIN_VERSION),
            "release_notes": data.get("release_notes", APP_RELEASE_NOTES),
        }
    except (FileNotFoundError, json.JSONDecodeError):
        return {
            "latest_version": APP_LATEST_VERSION,
            "latest_version_code": APP_LATEST_VERSION_CODE,
            "min_version": APP_MIN_VERSION,
            "release_notes": APP_RELEASE_NOTES,
        }


# All rate limits are "requests/period". Change in .env to tune.
RATE_LIMIT_DEFAULT = _env("RATE_LIMIT_DEFAULT", "200/minute")
RATE_LIMITS = {
    "register":             _env("RATE_LIMIT_REGISTER", "5/minute"),
    "login":                _env("RATE_LIMIT_LOGIN", "10/minute"),
    "send_otp":             _env("RATE_LIMIT_SEND_OTP", "3/minute"),
    "verify_otp":           _env("RATE_LIMIT_VERIFY_OTP", "5/minute"),
    "reset_password":       _env("RATE_LIMIT_RESET_PASSWORD", "5/minute"),
    "refresh":              _env("RATE_LIMIT_REFRESH", "60/minute"),
    "lookup_mobile":        _env("RATE_LIMIT_LOOKUP_MOBILE", "30/minute"),
    "score_delivery":       _env("RATE_LIMIT_SCORE", "120/minute"),
    "undo":                 _env("RATE_LIMIT_UNDO", "30/minute"),
    "end_over":             _env("RATE_LIMIT_END_OVER", "30/minute"),
    "end_innings":          _env("RATE_LIMIT_END_INNINGS", "10/minute"),
    "end_match":            _env("RATE_LIMIT_END_MATCH", "10/minute"),
    "revert":               _env("RATE_LIMIT_REVERT", "10/minute"),
    "broadcast":            _env("RATE_LIMIT_BROADCAST", "20/minute"),
    "create_post":          _env("RATE_LIMIT_CREATE_POST", "30/minute"),
    "list_posts":           _env("RATE_LIMIT_LIST_POSTS", "60/minute"),
    "like":                 _env("RATE_LIMIT_LIKE", "60/minute"),
    "comment":              _env("RATE_LIMIT_COMMENT", "30/minute"),
    "list_matches":         _env("RATE_LIMIT_LIST_MATCHES", "60/minute"),
    "list_tournaments":     _env("RATE_LIMIT_LIST_TOURNAMENTS", "60/minute"),
    "create_tournament":    _env("RATE_LIMIT_CREATE_TOURNAMENT", "10/minute"),
    "create_team":          _env("RATE_LIMIT_CREATE_TEAM", "20/minute"),
    "create_match":         _env("RATE_LIMIT_CREATE_MATCH", "20/minute"),
    "create_player":        _env("RATE_LIMIT_CREATE_PLAYER", "30/minute"),
    "wallet_read":          _env("RATE_LIMIT_WALLET_READ", "60/minute"),
    "wallet_write":         _env("RATE_LIMIT_WALLET_WRITE", "20/minute"),
}


def validate_config():
    """Validate configuration and warn on insecure/dev settings."""
    import warnings

    is_production = ENVIRONMENT.lower() in ("production", "prod")

    if not SECRET_KEY:
        raise RuntimeError("[CONFIG] FATAL: SECRET_KEY is not set. Add it to .env")

    if SECRET_KEY == "creckstars-secret-change-in-production":
        if is_production:
            raise RuntimeError(
                "[CONFIG] FATAL: SECRET_KEY is set to the default placeholder in production. "
                "Set a strong SECRET_KEY environment variable (at least 32 characters)."
            )
        warnings.warn(
            "[CONFIG] SECRET_KEY is set to the default placeholder. "
            "Set a strong SECRET_KEY in .env for production!",
            stacklevel=2,
        )

    if is_production and len(SECRET_KEY) < 32:
        raise RuntimeError("[CONFIG] FATAL: SECRET_KEY is too short. Use at least 32 characters.")

    if not DB_HOST or not DB_USER or not DB_NAME:
        raise RuntimeError("[CONFIG] Database config incomplete. Check DB_HOST, DB_USER, DB_NAME in .env")

    if is_production and CORS_ORIGINS == "*":
        warnings.warn("[CONFIG] CORS_ORIGINS is '*'. Fine for mobile APIs, restrict for web.", stacklevel=2)

    if is_production and PAYMENTS_DEMO_ENABLED and not (RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET):
        warnings.warn(
            "[CONFIG] PAYMENTS_DEMO_ENABLED in production — packs and plans are granted without payment. "
            "Set RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET to take real payments.",
            stacklevel=2,
        )
    if is_production and ADS_DEMO_ENABLED and not ADMOB_SSV_ENABLED:
        warnings.warn(
            "[CONFIG] ADS_DEMO_ENABLED in production — ad rewards are not verified by an ad network.",
            stacklevel=2,
        )

    if OTP_BYPASS_ENABLED:
        msg = "[CONFIG] OTP_BYPASS_ENABLED — any 6-digit OTP will be accepted. Flip OTP_BYPASS_ENABLED=false once DLT SMS delivery is live."
        if is_production:
            raise RuntimeError(msg.replace("[CONFIG]", "[CONFIG] FATAL:"))
        warnings.warn(msg, stacklevel=2)


# Cache TTLs (seconds) — centralised so tuning is easy
CACHE_TTL_USER_PROFILE = 300
CACHE_TTL_USER_SEARCH = 60
CACHE_TTL_MENTION_SEARCH = 30
CACHE_TTL_FOLLOWERS = 120
CACHE_TTL_STANDINGS = 60
CACHE_TTL_PLAYER_STATS = 30
CACHE_TTL_USER_STATS = 60
CACHE_TTL_LIVE_STATE = 5        # hot path
CACHE_TTL_LIVE_STATE_DONE = 300
CACHE_TTL_SCORECARD = 60
CACHE_TTL_SCORECARD_DONE = 600
CACHE_TTL_COMMENTARY = 30

MAX_PROFILE_PHOTO_SIZE = 5 * 1024 * 1024
MAX_POST_IMAGE_SIZE = 10 * 1024 * 1024
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
PROFILE_PHOTO_MAX_WIDTH = 512
POST_IMAGE_MAX_WIDTH = 1024

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 100
MAX_COMMENT_DEPTH = 20
MAX_COMMENTS_PER_PAGE = 500
