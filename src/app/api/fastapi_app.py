import os
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send
from src.database.postgres.db import db
from starlette.middleware.gzip import GZipMiddleware
from src.app.api.routers import main_router
from src.app.api.config import CORS_ORIGINS, validate_config
from src.app.api.rate_limiter import limiter, rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from src.utils.logger import request_id_var, get_logger

_startup_logger = get_logger("startup")

UPLOADS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "uploads")

# Import schemas so they are registered with Base
import src.database.postgres.schemas.user_schema  # noqa
import src.database.postgres.schemas.team_schema  # noqa
import src.database.postgres.schemas.player_schema  # noqa
import src.database.postgres.schemas.team_player_schema  # noqa
import src.database.postgres.schemas.venue_schema  # noqa
import src.database.postgres.schemas.tournament_schema  # noqa
import src.database.postgres.schemas.tournament_team_schema  # noqa
import src.database.postgres.schemas.match_schema  # noqa
import src.database.postgres.schemas.match_squad_schema  # noqa
import src.database.postgres.schemas.innings_schema  # noqa
import src.database.postgres.schemas.over_schema  # noqa
import src.database.postgres.schemas.delivery_schema  # noqa
import src.database.postgres.schemas.batting_scorecard_schema  # noqa
import src.database.postgres.schemas.bowling_scorecard_schema  # noqa
import src.database.postgres.schemas.fall_of_wicket_schema  # noqa
import src.database.postgres.schemas.partnership_schema  # noqa
import src.database.postgres.schemas.match_event_schema  # noqa
import src.database.postgres.schemas.post_schema  # noqa
import src.database.postgres.schemas.tournament_stage_schema  # noqa
import src.database.postgres.schemas.tournament_group_schema  # noqa
import src.database.postgres.schemas.tournament_group_team_schema  # noqa
import src.database.postgres.schemas.push_token_schema  # noqa


CORS_HEADERS = {
    "access-control-allow-origin": CORS_ORIGINS,
    "access-control-allow-methods": "GET, POST, PUT, DELETE, OPTIONS, PATCH",
    "access-control-allow-headers": "content-type, authorization, x-requested-with, accept, origin",
    # Headers that browser clients must be able to read off responses. Native
    # RN bypasses CORS but web builds / future clients do not; `X-Next-Cursor`
    # drives keyset pagination and `X-Request-ID` is read for log correlation.
    "access-control-expose-headers": "x-next-cursor, x-request-id",
    "access-control-max-age": "86400",
}

# Pre-encode CORS headers as bytes at module level to avoid per-request encoding
CORS_HEADERS_ENCODED = [
    (k.encode(), v.encode()) for k, v in CORS_HEADERS.items()
]


class RequestTracingMiddleware:
    """Injects X-Request-ID into every request for end-to-end log correlation."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Use client-provided request ID or generate one
        headers = dict(scope.get("headers", []))
        req_id = headers.get(b"x-request-id", b"").decode() or uuid.uuid4().hex[:16]

        # Set context var for structured logging
        token = request_id_var.set(req_id)

        async def send_with_request_id(message):
            if message["type"] == "http.response.start":
                new_headers = list(message.get("headers", []))
                new_headers.append((b"x-request-id", req_id.encode()))
                message = {**message, "headers": new_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_var.reset(token)


class SlowRequestMiddleware:
    """Logs requests slower than SLOW_REQUEST_MS so weekend degradation surfaces early."""

    def __init__(self, app: ASGIApp):
        self.app = app
        import os, time
        self._time = time
        self._threshold_ms = int(os.getenv("SLOW_REQUEST_MS", "250"))
        self._logger = get_logger("slow_request")

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = self._time.perf_counter()
        status_holder = {"code": 0}

        async def send_capturing(message):
            if message["type"] == "http.response.start":
                status_holder["code"] = message.get("status", 0)
            await send(message)

        try:
            await self.app(scope, receive, send_capturing)
        finally:
            dur_ms = (self._time.perf_counter() - start) * 1000.0
            if dur_ms >= self._threshold_ms:
                self._logger.warning(
                    "slow_request",
                    extra={"extra_data": {
                        "method": scope.get("method"),
                        "path": scope.get("path"),
                        "status": status_holder["code"],
                        "duration_ms": round(dur_ms, 1),
                    }},
                )


class CORSMiddleware:
    """Pure ASGI CORS middleware — no BaseHTTPMiddleware, no Starlette CORSMiddleware.
    This avoids all known issues with header duplication and streaming."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Handle preflight
        method = scope.get("method", "")
        if method == "OPTIONS":
            response = Response(status_code=200, headers=CORS_HEADERS)
            await response(scope, receive, send)
            return

        # For normal requests, inject CORS headers into the response
        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                headers = dict(message.get("headers", []))
                # Add CORS headers
                new_headers = list(message.get("headers", []))
                new_headers.extend(CORS_HEADERS_ENCODED)
                message = {**message, "headers": new_headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _startup_logger.info("Lifespan starting...")
    # Schema managed via schema.sql — no migrations on startup
    try:
        validate_config()
        _startup_logger.info("Config validated")
    except Exception as e:
        _startup_logger.error(f"Config FATAL: {e}")
        raise
    # Start Redis Pub/Sub subscriber for WebSocket multi-instance support
    _ws_started = False
    try:
        from src.services.websocket_service import ws_manager
        await ws_manager.start_subscriber()
        _ws_started = True
        _startup_logger.info("WS subscriber started")
    except Exception as e:
        _startup_logger.warning(f"WS subscriber failed (non-fatal): {e}")
    # Start notification worker (Observer on same Redis event bus)
    _notif_started = False
    try:
        from src.services.notification_service import notification_worker
        await notification_worker.start()
        _notif_started = True
        _startup_logger.info("Notifications worker started")
    except Exception as e:
        _startup_logger.warning(f"Notifications worker failed (non-fatal): {e}")

    yield

    # ── Graceful shutdown ──
    # Order matters: stop accepting new work, drain in-flight, then close sockets.
    _startup_logger.info("Lifespan shutting down...")
    try:
        from src.utils.background_tasks import drain as _drain_bg
        await _drain_bg(timeout=10.0)
        _startup_logger.info("Background tasks drained")
    except Exception as e:
        _startup_logger.warning(f"Background task drain failed: {e}")
    try:
        from src.utils.http_client import close_http_client
        await close_http_client()
        _startup_logger.info("HTTP client closed")
    except Exception as e:
        _startup_logger.warning(f"HTTP client close failed: {e}")
    if _notif_started:
        try:
            from src.services.notification_service import notification_worker
            await notification_worker.stop()
            _startup_logger.info("Notifications worker stopped")
        except Exception as e:
            _startup_logger.warning(f"Notifications worker stop failed: {e}")
    if _ws_started:
        try:
            from src.services.websocket_service import ws_manager
            # Close every open WebSocket so clients reconnect to a healthy worker.
            for match_id, conns in list(ws_manager.active_connections.items()):
                for ws in list(conns):
                    try:
                        await ws.close(code=1012, reason="server restart")
                    except Exception:
                        pass
                    ws_manager.disconnect(ws, match_id)
            # Cancel the subscriber task so the Redis pubsub loop exits cleanly.
            sub_task = getattr(ws_manager, "_subscriber_task", None)
            if sub_task and not sub_task.done():
                sub_task.cancel()
            _startup_logger.info("WebSocket connections drained")
        except Exception as e:
            _startup_logger.warning(f"WS drain failed: {e}")
    try:
        from src.database.redis.redis_client import redis_client
        await redis_client.close()
        _startup_logger.info("Redis client closed")
    except Exception as e:
        _startup_logger.warning(f"Redis close failed: {e}")
    try:
        await db.async_engine.dispose()
        _startup_logger.info("DB engine disposed")
    except Exception as e:
        _startup_logger.warning(f"DB dispose failed: {e}")


try:
    from fastapi.responses import ORJSONResponse
    default_response = ORJSONResponse
except ImportError:
    default_response = None

app = FastAPI(
    title="CRIXONE API",
    version="1.0.0",
    lifespan=lifespan,
    default_response_class=default_response or None,
)

# GZip compression — 60-70% smaller responses
app.add_middleware(GZipMiddleware, minimum_size=500)

# Single pure-ASGI CORS middleware — no conflicts
app.add_middleware(CORSMiddleware)

# Request tracing — adds X-Request-ID to every request/response for log correlation
app.add_middleware(RequestTracingMiddleware)

# Surface slow requests so weekend degradation is visible in logs
app.add_middleware(SlowRequestMiddleware)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

# Global exception handler — full trace logged server-side; clients never see internals
import traceback as _tb
from fastapi.responses import JSONResponse as _JSONResp
from src.utils.logger import get_logger as _get_logger
from src.app.api.config import ENVIRONMENT as _ENV
_err_logger = _get_logger("unhandled")
_IS_DEV = _ENV.lower() not in ("production", "prod")

@app.exception_handler(Exception)
async def _unhandled_exception_handler(request, exc):
    tb_str = _tb.format_exc()
    req_id = request.headers.get("x-request-id") or (
        request.scope.get("headers", [])
    )
    _err_logger.error(
        "Unhandled exception",
        extra={"extra_data": {
            "exc_type": type(exc).__name__,
            "method": request.method,
            "path": str(request.url.path),
            "traceback": tb_str,
        }},
    )
    body = {"detail": "Internal server error"}
    if _IS_DEV:
        body["exc_type"] = type(exc).__name__
        body["message"] = str(exc)
        body["path"] = str(request.url.path)
    return _JSONResp(status_code=500, content=body)

app.include_router(main_router)

from src.app.api.site_pages import router as site_pages_router, PAGES as SITE_PAGES, ADSENSE_TAG
app.include_router(site_pages_router)
from src.app.api.public_pages import router as public_pages_router, sitemap_paths
app.include_router(public_pages_router)

# Serve uploaded files
os.makedirs(UPLOADS_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOADS_DIR), name="uploads")

# Serve APK releases
from src.app.api.config import APK_DIR
os.makedirs(APK_DIR, exist_ok=True)


# NOTE: /.well-known/assetlinks.json is served by share_router (env-driven,
# reads APP_SHA256_FINGERPRINT) which is registered first and wins. The old
# hardcoded handler here was dead code with a stale fingerprint — removed.

_BRAND_DIR = os.path.dirname(os.path.abspath(__file__))


@app.get("/logo.png")
async def brand_logo():
    from fastapi.responses import FileResponse
    return FileResponse(os.path.join(_BRAND_DIR, "static_logo.png"), media_type="image/png")


@app.get("/favicon.png")
async def brand_favicon():
    from fastapi.responses import FileResponse
    return FileResponse(os.path.join(_BRAND_DIR, "static_favicon.png"), media_type="image/png")


_LEGAL_CSS = """
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0A1628;color:#C7D2E0;line-height:1.7;-webkit-font-smoothing:antialiased}
.wrap{max-width:760px;margin:0 auto;padding:34px 22px 64px}
.top{display:inline-flex;align-items:center;gap:10px;text-decoration:none;color:#fff;font-weight:800;font-size:17px;margin-bottom:30px}
.top .mk{width:32px;height:32px;border-radius:9px}
h1{color:#fff;font-size:30px;font-weight:800;letter-spacing:-.5px}
.upd{color:#6B7C93;font-size:13px;margin:6px 0 26px}
.doc h2{color:#fff;font-size:19px;font-weight:700;margin:28px 0 10px}
.doc p{margin-bottom:12px;color:#AEBBCC}
.doc ul{margin:0 0 14px 20px;color:#AEBBCC}
.doc li{margin-bottom:7px}
.doc a{color:#42A5F5;text-decoration:none}
.doc strong{color:#D7E0EC}
.foot{margin-top:44px;padding-top:22px;border-top:1px solid rgba(255,255,255,.08);font-size:12.5px;color:#6B7C93}
.foot a{color:#8AA0B8;text-decoration:none}
"""


def _legal_html(title: str, updated: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'/>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
        f"<title>{title} — CRIXONE</title>"
        "<meta name='theme-color' content='#010006'/>"
        "<link rel='icon' type='image/png' href='/favicon.png'/>"
        "<style>" + _LEGAL_CSS + "</style>" + ADSENSE_TAG + "</head><body><div class='wrap'>"
        "<a href='/' class='top'><img src='/logo.png' class='mk' alt=''/><span>CRIXONE</span></a>"
        f"<h1>{title}</h1><p class='upd'>Last updated: {updated}</p>"
        f"<div class='doc'>{body}</div>"
        "<div class='foot'>&copy; 2026 CRIXONE &middot; <a href='/'>Home</a> &middot; "
        "<a href='/guides'>Guides</a> &middot; <a href='/contact'>Contact</a> &middot; <a href='/privacy'>Privacy</a> &middot; <a href='/terms'>Terms</a> &middot; "
        "<a href='mailto:crixone.in@gmail.com'>crixone.in@gmail.com</a></div>"
        "</div></body></html>"
    )


_PRIVACY_BODY = """
<p>CRIXONE (&ldquo;we&rdquo;, &ldquo;us&rdquo;) provides a cricket scoring, tournament and statistics app. This policy explains what we collect, why, and your choices. By using CRIXONE you agree to this policy.</p>
<h2>Information we collect</h2>
<ul>
<li><strong>Account details</strong> &mdash; your name and mobile number (required to create an account), and email address (optional).</li>
<li><strong>Profile details you choose to add</strong> &mdash; username, date of birth, city/state/country, bio, and batting/bowling style. All optional.</li>
<li><strong>Approximate location</strong> &mdash; only if you grant permission, and only while the app is open, to show nearby matches, tournaments and venues. We do not track location in the background.</li>
<li><strong>Cricket activity</strong> &mdash; matches, scores, teams, tournaments, statistics, favourites and follows you create or interact with.</li>
<li><strong>Diagnostics</strong> &mdash; anonymous crash and error logs to keep the app stable.</li>
</ul>
<p>We do <strong>not</strong> collect photos, contacts, or precise GPS location, and the Android app contains no advertising or third-party analytics trackers. Our website may show ads, as described under <strong>Advertising on the website</strong> below.</p>
<h2>How we use your information</h2>
<ul>
<li>To create and secure your account and verify your phone number.</li>
<li>To provide scoring, tournaments, scorecards, stats and leaderboards.</li>
<li>To show nearby matches and venues (only with location permission).</li>
<li>To diagnose crashes and improve reliability.</li>
</ul>
<h2>Phone verification</h2>
<p>We verify your mobile number with a one-time password (OTP) sent by SMS through our messaging provider, Message Central (VerifyNow). Your number is shared with them solely to deliver that SMS, not for their own use.</p>
<h2>Sharing</h2>
<p>We do not sell your data, and we do not give your account details or phone number to advertisers. We share data only with service providers who help us operate the app (such as the SMS provider above), as needed to provide the service or where required by law.</p>
<h2>Advertising on the website</h2>
<p>Our website (crixone.in and app.crixone.in) may show ads served by Google AdSense. Google and its partners use cookies to serve ads based on your visits to this and other websites. You can turn off personalised advertising at <a href='https://www.google.com/settings/ads'>Google Ads Settings</a>, and learn how Google uses data at <a href='https://policies.google.com/technologies/partner-sites'>policies.google.com/technologies/partner-sites</a>.</p>
<h2>Data retention and deletion</h2>
<p>We keep your data while your account is active. You can delete your account at any time in the app under <strong>Settings &rarr; Delete Account</strong>, which removes or anonymises your personal data. You may also request deletion by emailing <a href='mailto:crixone.in@gmail.com'>crixone.in@gmail.com</a>.</p>
<h2>Security</h2>
<p>All traffic between the app and our servers is encrypted in transit (HTTPS/WSS). Authentication tokens are stored in your device&rsquo;s secure keystore.</p>
<h2>Children</h2>
<p>CRIXONE is not directed to children under 13, and we do not knowingly collect data from them.</p>
<h2>Changes</h2>
<p>We may update this policy from time to time. Material changes will be reflected here with a new &ldquo;last updated&rdquo; date.</p>
<h2>Contact</h2>
<p>Questions? Email <a href='mailto:crixone.in@gmail.com'>crixone.in@gmail.com</a>.</p>
"""


_TERMS_BODY = """
<p>These Terms govern your use of the CRIXONE app and website (the &ldquo;Service&rdquo;). By using the Service you agree to these Terms. If you do not agree, please do not use the Service.</p>
<h2>Eligibility</h2>
<p>You must be at least 13 years old to use CRIXONE. If you are under the age of majority in your country, you may use it only with the involvement of a parent or guardian.</p>
<h2>Your account</h2>
<p>You are responsible for the accuracy of your account details and for keeping your account secure, including activity that happens under your account.</p>
<h2>Acceptable use</h2>
<ul>
<li>Do not use the Service for any unlawful, abusive, or fraudulent purpose.</li>
<li>Do not upload or post content that is illegal, hateful, harassing, or infringes others&rsquo; rights.</li>
<li>Do not attempt to disrupt, reverse-engineer, or gain unauthorised access to the Service.</li>
</ul>
<h2>Your content</h2>
<p>You retain ownership of the match data, team and player information, and other content you create. You grant CRIXONE a licence to store, display and share that content as needed to operate the Service (for example, showing a shared live scorecard).</p>
<h2>Availability</h2>
<p>The Service is provided on an &ldquo;as is&rdquo; and &ldquo;as available&rdquo; basis. We do not guarantee uninterrupted or error-free operation and may change or discontinue features.</p>
<h2>Limitation of liability</h2>
<p>To the maximum extent permitted by law, CRIXONE is not liable for indirect, incidental, or consequential damages arising from your use of the Service.</p>
<h2>Termination</h2>
<p>You may stop using the Service and delete your account at any time. We may suspend or terminate accounts that violate these Terms.</p>
<h2>Changes</h2>
<p>We may update these Terms; continued use after changes means you accept the updated Terms.</p>
<h2>Governing law</h2>
<p>These Terms are governed by the laws of India.</p>
<h2>Contact</h2>
<p>Questions? Email <a href='mailto:crixone.in@gmail.com'>crixone.in@gmail.com</a>.</p>
"""


@app.get("/privacy", response_class=HTMLResponse)
async def privacy_policy():
    return HTMLResponse(_legal_html("Privacy Policy", "22 December 2026", _PRIVACY_BODY))


@app.get("/terms", response_class=HTMLResponse)
async def terms_of_service():
    return HTMLResponse(_legal_html("Terms of Service", "3 July 2026", _TERMS_BODY))


_LANDING_TEMPLATE = open(os.path.join(_BRAND_DIR, "landing.html"), encoding="utf-8").read()


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    import json as _json
    from src.app.api.config import APP_DOWNLOAD_URL, PUBLIC_BASE_URL, WEB_APP_URL, get_app_version_info, get_store_url
    base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    web = WEB_APP_URL
    store = APP_DOWNLOAD_URL
    play = f'<a href="{store}" class="btn btn-g btn-lg">Get it on Google Play</a>' if store else ""
    if web:
        nav_auth = f'<a href="{web}" class="btn-t">Open app</a><a href="{web}/login" class="btn-t">Log in</a><a href="{web}/register" class="btn btn-p btn-sm">Sign up free</a>'
        hero_ctas = f'<a href="{web}/register" class="btn btn-p btn-lg">Sign up free</a><a href="{web}" class="btn btn-g btn-lg">Open the app</a>' + play
        band_ctas = f'<a href="{web}/register" class="btn btn-w btn-lg">Create free account</a><a href="{web}/login" class="btn btn-o btn-lg">Log in</a>'
        foot_links = f'<a class="l" href="{web}">Open the app</a><a class="l" href="{web}/register">Sign up</a><a class="l" href="{web}/login">Log in</a>'
        foot_links += f'<a class="l" href="{store}">Android app</a>' if store else ""
        platform_note = "On the web and on Android" if store else "Works in any browser &middot; Android app coming soon"
        step1 = "Open CRIXONE in your browser" + (" or install the Android app" if store else "") + ", enter your mobile number and verify it with the OTP."
        start_q = "How do I start?"
        start_a = "Tap &ldquo;Sign up free&rdquo;, enter your mobile number and verify it with the OTP. Then create a match or a tournament and start scoring."
        devices_a = "Any phone, tablet or computer with a modern browser, including iPhone and Android." + (" There is also an Android app on Google Play." if store else " An Android app is coming soon.")
        desc_tail = "Free to start in your browser" + (" and on Google Play." if store else ".")
    else:
        store = store or get_store_url()
        nav_auth = f'<a href="{store}" class="btn btn-p btn-sm">Get the app</a>'
        hero_ctas = f'<a href="{store}" class="btn btn-p btn-lg">Get it on Google Play</a><a href="#features" class="btn btn-g btn-lg">See features</a>'
        band_ctas = f'<a href="{store}" class="btn btn-w btn-lg">Get it on Google Play</a>'
        foot_links = f'<a class="l" href="{store}">Android app</a>'
        platform_note = "Available on Google Play"
        step1 = "Install CRIXONE from Google Play, enter your mobile number and verify it with the OTP."
        start_q = "How do I get the app?"
        start_a = "Tap &ldquo;Get it on Google Play&rdquo;, install it, then sign up with your mobile number."
        devices_a = "Android phones, through Google Play."
        desc_tail = "Free on Google Play."
    ld = _json.dumps([{
        "@context": "https://schema.org", "@type": "WebSite", "name": "CRIXONE", "alternateName": "Crixone", "url": base + "/",
    }, {
        "@context": "https://schema.org", "@type": "Organization", "name": "CRIXONE", "url": base + "/",
        "logo": base + "/logo.png", "email": "crixone.in@gmail.com",
    }, {
        "@context": "https://schema.org", "@type": "WebApplication", "name": "CRIXONE",
        "url": base + "/", "applicationCategory": "SportsApplication", "operatingSystem": "Web, Android",
        "description": "Live ball-by-ball cricket scoring, tournament management, team stats and leaderboards.",
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "INR"},
    }])
    html = _LANDING_TEMPLATE
    for key, value in {
        "BASE": base, "LD": ld, "DESC_TAIL": desc_tail, "NAV_AUTH": nav_auth, "HERO_CTAS": hero_ctas,
        "BAND_CTAS": band_ctas, "FOOT_LINKS": foot_links, "PLATFORM_NOTE": platform_note, "STEP1": step1,
        "START_Q": start_q, "START_A": start_a, "DEVICES_A": devices_a,
        "VERSION": get_app_version_info()["latest_version"],
    }.items():
        html = html.replace("{{" + key + "}}", value)
    return HTMLResponse(html)


@app.get("/google{token}.html", include_in_schema=False)
def google_site_verification(token: str):
    from fastapi import HTTPException
    from fastapi.responses import PlainTextResponse
    from src.app.api.config import GOOGLE_SITE_VERIFICATION
    if token not in GOOGLE_SITE_VERIFICATION:
        raise HTTPException(status_code=404, detail="Not Found")
    return PlainTextResponse(f"google-site-verification: google{token}.html", media_type="text/html")


@app.get("/robots.txt", include_in_schema=False)
def robots_txt(request: Request):
    from fastapi.responses import PlainTextResponse
    from src.app.api.config import PUBLIC_BASE_URL
    base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    return PlainTextResponse(f"User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /uploads/\nSitemap: {base}/sitemap.xml\n")


@app.get("/sitemap.xml", include_in_schema=False)
async def sitemap_xml(request: Request):
    from fastapi.responses import Response
    from src.app.api.config import PUBLIC_BASE_URL
    base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    paths = [("", None), *((slug, None) for slug in SITE_PAGES), ("privacy", None), ("terms", None), *await sitemap_paths()]
    body = "".join(
        f"<url><loc>{base}/{path}</loc>" + (f"<lastmod>{day}</lastmod>" if day else "") + "</url>" for path, day in paths
    )
    return Response(
        f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>',
        media_type="application/xml",
    )


@app.get("/api")
def api_root():
    return {"message": "CRIXONE API is running"}


_health_cache = {"data": None, "ts": 0}


@app.get("/health")
async def health():
    """Liveness check — cheap, always returns 200 if the process is up.
    Use as the LB/monitor liveness probe; cached for 3s to keep it fast."""
    import time as _t
    now = _t.time()
    if _health_cache["data"] and now - _health_cache["ts"] < 3:
        return _health_cache["data"]

    ws_stats = {}
    try:
        from src.services.websocket_service import ws_manager
        ws_stats = {
            "total_connections": ws_manager.get_total_connections(),
            "active_matches": len(ws_manager.get_active_match_ids()),
        }
    except Exception:
        pass

    result = {"status": "ok", "websocket": ws_stats}
    _health_cache["data"] = result
    _health_cache["ts"] = now
    return result


@app.get("/readiness")
async def readiness():
    """Readiness probe — checks DB + Redis. Returns 503 on degraded state so
    the load balancer can drain traffic from a failing instance. Never cached."""
    from sqlalchemy import text
    db_ok = False
    redis_ok = False
    db_error = None
    redis_error = None
    try:
        async with db.AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
            db_ok = True
    except Exception as e:
        db_error = type(e).__name__
    try:
        from src.database.redis.redis_client import redis_client
        r = await redis_client.get_client()
        if r:
            await r.ping()
            redis_ok = True
        else:
            redis_error = "redis client unavailable"
    except Exception as e:
        redis_error = type(e).__name__

    body = {"status": "ready" if (db_ok and redis_ok) else "not_ready",
            "db": db_ok, "redis": redis_ok}
    if db_error:
        body["db_error"] = db_error
    if redis_error:
        body["redis_error"] = redis_error
    return Response(
        content=__import__("json").dumps(body),
        status_code=200 if (db_ok and redis_ok) else 503,
        media_type="application/json",
    )
