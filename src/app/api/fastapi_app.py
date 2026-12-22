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
        "<style>" + _LEGAL_CSS + "</style></head><body><div class='wrap'>"
        "<a href='/' class='top'><img src='/logo.png' class='mk' alt=''/><span>CRIXONE</span></a>"
        f"<h1>{title}</h1><p class='upd'>Last updated: {updated}</p>"
        f"<div class='doc'>{body}</div>"
        "<div class='foot'>&copy; 2026 CRIXONE &middot; <a href='/'>Home</a> &middot; "
        "<a href='/privacy'>Privacy</a> &middot; <a href='/terms'>Terms</a> &middot; "
        "<a href='mailto:support@crixone.in'>support@crixone.in</a></div>"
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
<p>We do <strong>not</strong> collect photos, contacts, or precise GPS location, and the app contains no advertising or third-party analytics trackers.</p>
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
<p>We do not sell your data and do not share it with third parties for advertising. We share data only with service providers who help us operate the app (such as the SMS provider above), as needed to provide the service or where required by law.</p>
<h2>Data retention and deletion</h2>
<p>We keep your data while your account is active. You can delete your account at any time in the app under <strong>Settings &rarr; Delete Account</strong>, which removes or anonymises your personal data. You may also request deletion by emailing <a href='mailto:support@crixone.in'>support@crixone.in</a>.</p>
<h2>Security</h2>
<p>All traffic between the app and our servers is encrypted in transit (HTTPS/WSS). Authentication tokens are stored in your device&rsquo;s secure keystore.</p>
<h2>Children</h2>
<p>CRIXONE is not directed to children under 13, and we do not knowingly collect data from them.</p>
<h2>Changes</h2>
<p>We may update this policy from time to time. Material changes will be reflected here with a new &ldquo;last updated&rdquo; date.</p>
<h2>Contact</h2>
<p>Questions? Email <a href='mailto:support@crixone.in'>support@crixone.in</a>.</p>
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
<p>Questions? Email <a href='mailto:support@crixone.in'>support@crixone.in</a>.</p>
"""


@app.get("/privacy", response_class=HTMLResponse)
async def privacy_policy():
    return HTMLResponse(_legal_html("Privacy Policy", "3 July 2026", _PRIVACY_BODY))


@app.get("/terms", response_class=HTMLResponse)
async def terms_of_service():
    return HTMLResponse(_legal_html("Terms of Service", "3 July 2026", _TERMS_BODY))


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    """Landing page — shareable link to download the app."""
    from fastapi.responses import HTMLResponse
    from src.app.api.config import get_app_version_info, get_store_url
    info = get_app_version_info()
    v = info["latest_version"]
    notes = info["release_notes"]
    short_note = notes.split('.')[0] if '.' in notes else notes
    from src.app.api.config import APP_DOWNLOAD_URL, PUBLIC_BASE_URL, WEB_APP_URL
    import json as _json
    base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    web = WEB_APP_URL
    has_app = bool(APP_DOWNLOAD_URL)
    store_url = get_store_url() if has_app else (f"{web}/register" if web else "#features")
    play_svg = '''<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#00C4B3" d="M3.9 2.05 14.3 12 3.9 21.95a1.2 1.2 0 0 1-.6-1.05V3.1c0-.45.24-.84.6-1.05z"/><path fill="#FFCE3D" d="M17.9 8.55 14.3 12l3.6 3.45 3-1.72c.86-.5.86-1.96 0-2.46l-3-1.72z"/><path fill="#EA4335" d="M3.9 2.05c.2-.12.45-.16.72 0L18 9.35 15.1 11 4.3 3.1a1.6 1.6 0 0 0-.4-1.05z"/><path fill="#3BCCFF" d="M4.3 20.9 15.1 13l2.9 1.65-13.38 7.3c-.27.16-.52.12-.72 0 .25-.28.4-.65.4-1.05z"/></svg>'''
    play_btn = f'<a href="{store_url}" class="btn-primary">{play_svg}Get it on Google Play</a>' if has_app else ""
    if web:
        nav_cta = f'<a href="{web}/login" class="login">Log in</a><a href="{web}/register" class="cta">Sign up</a>'
        hero_ctas = (
            f'<a href="{web}/register" class="btn-primary">Sign up free</a>'
            f'<a href="{web}/login" class="btn-secondary">Log in</a>' + play_btn.replace("btn-primary", "btn-secondary")
        )
        get_label = "Get the App" if has_app else "Sign up free"
        where = "Web &middot; Google Play" if has_app else "Works in any browser &middot; Android app coming soon"
        step1 = "Open CRIXONE in your browser" + (" or install from Google Play" if has_app else "") + ", verify your phone with OTP, and you&rsquo;re in &mdash; free, no credit card."
        faq_q = "How do I start?"
        faq_a = "Tap &ldquo;Sign up free&rdquo;, enter your phone number and verify it with the OTP. It works in the browser on any phone or computer" + (", and on Android from Google Play." if has_app else ". The Android app is coming soon.")
        desc_tail = "Free to use in your browser" + (" and on Google Play." if has_app else ".")
    else:
        nav_cta = f'<a href="{store_url}" class="cta">Get the App</a>'
        hero_ctas = play_btn + '<a href="#features" class="btn-secondary">See features &rarr;</a>'
        get_label = "Get the App"
        where = "Google Play"
        step1 = "Install from Google Play, verify your phone with OTP, and you&rsquo;re in &mdash; free forever, no credit card."
        faq_q = "How do I get the app?"
        faq_a = "Tap &ldquo;Get it on Google Play&rdquo; and install like any other app &mdash; then sign up with your phone number. Takes under a minute."
        desc_tail = "Free on Google Play."
    ld = _json.dumps({
        "@context": "https://schema.org", "@type": "WebApplication", "name": "CRIXONE",
        "url": base + "/", "applicationCategory": "SportsApplication", "operatingSystem": "Web, Android",
        "description": "Live ball-by-ball cricket scoring, tournament management, team stats and leaderboards.",
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "INR"},
    })
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>CRIXONE &mdash; Live Cricket Scoring &amp; Tournaments</title>
<meta name="description" content="CRIXONE is the all-in-one cricket app for live ball-by-ball scoring, tournament management, team stats and leaderboards. {desc_tail}"/>
<link rel="canonical" href="{base}/"/>
<meta property="og:url" content="{base}/"/>
<meta name="twitter:card" content="summary"/>
<script type="application/ld+json">{ld}</script>
<meta name="theme-color" content="#010006"/>
<link rel="icon" type="image/png" href="/favicon.png"/>
<link rel="apple-touch-icon" href="/logo.png"/>
<meta property="og:image" content="{base}/logo.png"/>
<meta property="og:title" content="CRIXONE &mdash; Live Cricket Scoring"/>
<meta property="og:description" content="Score live matches, run tournaments, track every run & wicket."/>
<meta property="og:type" content="website"/>
<meta property="og:site_name" content="CRIXONE"/>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
html{{scroll-behavior:smooth}}
body{{font-family:'SF Pro Display',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0A1628;color:#EAF0F8;min-height:100vh;overflow-x:hidden;-webkit-font-smoothing:antialiased}}

.wrap{{max-width:1080px;margin:0 auto;padding:0 24px}}

/* Nav */
.nav{{display:flex;align-items:center;justify-content:space-between;padding:22px 0}}
.brand{{display:flex;align-items:center;gap:10px;font-size:18px;font-weight:800;letter-spacing:-.3px;color:#fff;text-decoration:none}}
.brand .mark{{width:36px;height:36px;border-radius:10px;object-fit:cover;box-shadow:0 6px 18px rgba(30,136,229,.4)}}
.nav .links{{display:flex;gap:28px;font-size:14px;font-weight:500}}
.nav .links a{{color:#93A4BC;text-decoration:none;transition:color .15s}}
.nav .links a:hover{{color:#42A5F5}}
.nav .cta{{background:#1E88E5;color:#fff;padding:9px 18px;border-radius:100px;font-size:13px;font-weight:700;text-decoration:none;box-shadow:0 4px 14px rgba(30,136,229,.4);transition:transform .15s}}
.nav .cta:hover{{transform:translateY(-1px)}}
.nav .auth{{display:flex;align-items:center;gap:16px}}
.nav .login{{color:#EAF0F8;font-size:13px;font-weight:600;text-decoration:none}}
.nav .login:hover{{color:#42A5F5}}
@media(max-width:720px){{.nav .links{{display:none}}}}

/* Hero */
.hero{{padding:60px 0 80px;text-align:center;position:relative}}
.hero::before{{content:'';position:absolute;top:-40px;left:50%;transform:translateX(-50%);width:820px;height:520px;background:radial-gradient(ellipse at center,rgba(30,136,229,.22) 0%,transparent 62%);pointer-events:none;z-index:0}}
.hero > *{{position:relative;z-index:1}}
.hero-logo{{display:block;width:120px;height:120px;border-radius:27px;margin:0 auto 26px;box-shadow:0 20px 55px rgba(30,136,229,.45)}}
.badge{{display:inline-flex;align-items:center;gap:8px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.12);color:#42A5F5;font-size:12px;font-weight:700;padding:8px 16px;border-radius:100px;margin-bottom:24px}}
.badge .dot{{width:6px;height:6px;border-radius:50%;background:#22C55E;box-shadow:0 0 0 3px rgba(34,197,94,.25)}}
.hero h1{{font-size:52px;font-weight:800;letter-spacing:-1.5px;line-height:1.05;color:#fff;margin-bottom:20px}}
.hero h1 .hl{{background:linear-gradient(135deg,#42A5F5,#1E88E5);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent}}
.hero p.sub{{font-size:18px;color:#93A4BC;max-width:600px;margin:0 auto 36px;line-height:1.6}}
.hero .ctas{{display:flex;gap:14px;justify-content:center;flex-wrap:wrap}}
.hero .btn-primary{{display:inline-flex;align-items:center;gap:12px;background:#fff;color:#0A1628;font-size:15px;font-weight:800;padding:14px 30px;border-radius:100px;text-decoration:none;box-shadow:0 12px 34px rgba(0,0,0,.4);transition:all .2s}}
.hero .btn-primary:hover{{transform:translateY(-2px);box-shadow:0 16px 40px rgba(30,136,229,.35)}}
.hero .btn-primary svg{{width:22px;height:22px}}
.hero .btn-secondary{{display:inline-flex;align-items:center;gap:8px;background:rgba(255,255,255,.05);color:#EAF0F8;font-size:14px;font-weight:600;padding:16px 24px;border-radius:100px;text-decoration:none;border:1px solid rgba(255,255,255,.14);transition:all .2s}}
.hero .btn-secondary:hover{{border-color:#42A5F5;color:#42A5F5}}
.hero .meta{{margin-top:20px;font-size:12px;color:#7C8DA6;font-weight:500}}
.hero .meta b{{color:#EAF0F8}}
@media(max-width:720px){{.hero h1{{font-size:36px}}.hero p.sub{{font-size:16px}}}}

/* Stat strip */
.stats{{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:0 0 80px}}
.stat{{background:#121E30;border:1px solid rgba(255,255,255,.07);border-radius:16px;padding:24px 16px;text-align:center}}
.stat .n{{font-size:28px;font-weight:800;color:#fff;letter-spacing:-.5px}}
.stat .l{{font-size:11px;color:#7C8DA6;font-weight:700;text-transform:uppercase;letter-spacing:.8px;margin-top:6px}}
@media(max-width:720px){{.stats{{grid-template-columns:repeat(2,1fr)}}}}

/* Section heads */
.sec{{margin:0 0 80px}}
.sec-head{{text-align:center;margin-bottom:48px}}
.sec-head .eyebrow{{display:inline-block;font-size:12px;font-weight:700;color:#42A5F5;text-transform:uppercase;letter-spacing:1.5px;margin-bottom:12px}}
.sec-head h2{{font-size:36px;font-weight:800;color:#fff;letter-spacing:-1px;line-height:1.15}}
.sec-head p{{font-size:16px;color:#93A4BC;margin-top:12px;max-width:560px;margin-left:auto;margin-right:auto;line-height:1.6}}
@media(max-width:720px){{.sec-head h2{{font-size:28px}}}}

/* Features grid */
.feats{{display:grid;grid-template-columns:repeat(3,1fr);gap:20px}}
.f{{background:#121E30;border:1px solid rgba(255,255,255,.07);border-radius:18px;padding:28px 24px;transition:all .2s}}
.f:hover{{border-color:rgba(66,165,245,.5);transform:translateY(-4px);box-shadow:0 20px 40px rgba(0,0,0,.35)}}
.f .ic{{width:48px;height:48px;border-radius:12px;background:linear-gradient(135deg,rgba(30,136,229,.25) 0%,rgba(21,101,192,.15) 100%);display:flex;align-items:center;justify-content:center;font-size:22px;margin-bottom:18px}}
.f .t{{font-size:17px;font-weight:700;color:#fff;margin-bottom:8px}}
.f .d{{font-size:14px;color:#93A4BC;line-height:1.6}}
@media(max-width:900px){{.feats{{grid-template-columns:repeat(2,1fr)}}}}
@media(max-width:600px){{.feats{{grid-template-columns:1fr}}}}

/* How it works */
.steps{{display:grid;grid-template-columns:repeat(3,1fr);gap:24px;position:relative}}
.step{{background:#121E30;border:1px solid rgba(255,255,255,.07);border-radius:18px;padding:32px 24px;text-align:center;position:relative}}
.step .num{{width:44px;height:44px;border-radius:50%;background:linear-gradient(135deg,#42A5F5,#1565C0);color:#fff;font-size:18px;font-weight:800;display:flex;align-items:center;justify-content:center;margin:0 auto 18px;box-shadow:0 8px 20px rgba(30,136,229,.4)}}
.step .t{{font-size:17px;font-weight:700;color:#fff;margin-bottom:8px}}
.step .d{{font-size:14px;color:#93A4BC;line-height:1.6}}
@media(max-width:720px){{.steps{{grid-template-columns:1fr}}}}

/* Who's it for */
.who{{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}}
.who .w{{background:#121E30;border:1px solid rgba(255,255,255,.07);border-radius:16px;padding:24px 18px;text-align:center}}
.who .w .ic{{font-size:32px;margin-bottom:10px}}
.who .w .t{{font-size:14px;font-weight:700;color:#fff}}
.who .w .d{{font-size:12px;color:#93A4BC;margin-top:4px;line-height:1.5}}
@media(max-width:720px){{.who{{grid-template-columns:repeat(2,1fr)}}}}

/* FAQ */
.faq{{max-width:720px;margin:0 auto}}
.q{{background:#121E30;border:1px solid rgba(255,255,255,.07);border-radius:14px;padding:20px 24px;margin-bottom:12px}}
.q .t{{font-size:15px;font-weight:700;color:#fff;margin-bottom:6px}}
.q .a{{font-size:14px;color:#93A4BC;line-height:1.6}}

/* What's new card */
.new{{background:linear-gradient(135deg,#1E88E5 0%,#1565C0 100%);border-radius:22px;padding:40px 32px;color:#fff;text-align:center;box-shadow:0 20px 50px rgba(30,136,229,.3);margin-bottom:80px}}
.new .tag{{display:inline-block;background:rgba(255,255,255,.2);font-size:11px;font-weight:700;padding:6px 14px;border-radius:100px;text-transform:uppercase;letter-spacing:1px;margin-bottom:14px}}
.new h3{{font-size:24px;font-weight:800;margin-bottom:10px;letter-spacing:-.3px}}
.new p{{font-size:15px;opacity:.9;max-width:520px;margin:0 auto 22px;line-height:1.6}}
.new a{{display:inline-flex;align-items:center;gap:8px;background:#fff;color:#1565C0;font-size:14px;font-weight:700;padding:12px 26px;border-radius:100px;text-decoration:none;transition:transform .15s}}
.new a:hover{{transform:translateY(-1px)}}

/* Footer */
.foot{{border-top:1px solid rgba(255,255,255,.08);padding:40px 0;text-align:center}}
.foot .brand-sm{{font-size:14px;font-weight:700;color:#fff;margin-bottom:6px}}
.foot .copy{{font-size:12px;color:#64748B}}
.foot .links{{margin-top:14px;display:flex;gap:24px;justify-content:center;font-size:12px}}
.foot .links a{{color:#93A4BC;text-decoration:none}}
.foot .links a:hover{{color:#42A5F5}}
</style>
</head>
<body>

<!-- Nav -->
<div class="wrap">
  <nav class="nav">
    <a href="/" class="brand"><img class="mark" src="/logo.png" alt="CRIXONE logo"/>CRIXONE</a>
    <div class="links">
      <a href="#features">Features</a>
      <a href="#how">How it works</a>
      <a href="#who">Who it's for</a>
      <a href="#faq">FAQ</a>
    </div>
    <div class="auth">{nav_cta}</div>
  </nav>
</div>

<!-- Hero -->
<div class="wrap">
  <section class="hero">
    <img src="/logo.png" alt="CRIXONE" class="hero-logo"/>
    <div class="badge"><span class="dot"></span>Version {v} &middot; Now Live</div>
    <h1>Your cricket match.<br/><span class="hl">Tracked ball-by-ball.</span></h1>
    <p class="sub">Score live matches, run full tournaments, and keep every stat of every player &mdash; all in one beautifully simple app. Built for gully cricket, club leagues and serious tournaments.</p>
    <div class="ctas">{hero_ctas}</div>
    <div class="meta">Free &middot; <b>{where}</b> &middot; {short_note}</div>
  </section>
</div>

<!-- Stats -->
<div class="wrap">
  <div class="stats">
    <div class="stat"><div class="n">&#127951;</div><div class="l">Live Scoring</div></div>
    <div class="stat"><div class="n">&#127942;</div><div class="l">Tournaments</div></div>
    <div class="stat"><div class="n">&#128200;</div><div class="l">Player Stats</div></div>
    <div class="stat"><div class="n">&#129351;</div><div class="l">Leaderboards</div></div>
  </div>
</div>

<!-- Features -->
<div class="wrap">
  <section class="sec" id="features">
    <div class="sec-head">
      <span class="eyebrow">Features</span>
      <h2>Everything you need for cricket</h2>
      <p>From the first ball to the trophy lift &mdash; CRIXONE handles scoring, stats, standings and everything in between.</p>
    </div>
    <div class="feats">
      <div class="f">
        <div class="ic">&#127951;</div>
        <div class="t">Ball-by-Ball Scoring</div>
        <div class="d">Tap to score every delivery. Wides, no-balls, byes, leg-byes, wickets &mdash; all dismissal types supported with full cricket rules.</div>
      </div>
      <div class="f">
        <div class="ic">&#127942;</div>
        <div class="t">Tournaments</div>
        <div class="d">Run league stages, knockouts or hybrid formats. Auto-progression, group standings, points table and NRR calculated automatically.</div>
      </div>
      <div class="f">
        <div class="ic">&#128101;</div>
        <div class="t">Teams &amp; Squads</div>
        <div class="d">Create teams, manage squads, invite players. Career stats follow each player across every match they play.</div>
      </div>
      <div class="f">
        <div class="ic">&#128202;</div>
        <div class="t">Full Scorecards</div>
        <div class="d">Batting card, bowling figures, fall of wickets, partnerships and per-over runs graph &mdash; the whole match, saved.</div>
      </div>
      <div class="f">
        <div class="ic">&#127942;</div>
        <div class="t">Leaderboards</div>
        <div class="d">Orange Cap (runs), Purple Cap (wickets), strike rate, economy, best bowling, best batting &mdash; tournament-wide rankings live.</div>
      </div>
      <div class="f">
        <div class="ic">&#128279;</div>
        <div class="t">Share Anywhere</div>
        <div class="d">Share a live match or scorecard link to WhatsApp or Telegram &mdash; friends follow ball-by-ball in their browser, no install needed.</div>
      </div>
      <div class="f">
        <div class="ic">&#128225;</div>
        <div class="t">Live Updates</div>
        <div class="d">Real-time score sync via WebSocket. Everyone watching sees the same ball at the same time &mdash; no refresh needed.</div>
      </div>
      <div class="f">
        <div class="ic">&#127919;</div>
        <div class="t">Shot Zones</div>
        <div class="d">Tag where every run is scored to map a batter&rsquo;s scoring areas &mdash; richer analysis than plain numbers.</div>
      </div>
      <div class="f">
        <div class="ic">&#128274;</div>
        <div class="t">Secure &amp; Private</div>
        <div class="d">Encrypted connections (HTTPS), secure login with OTP, your data stays yours. No ads, no tracking.</div>
      </div>
    </div>
  </section>
</div>

<!-- How it works -->
<div class="wrap">
  <section class="sec" id="how">
    <div class="sec-head">
      <span class="eyebrow">How it works</span>
      <h2>Start scoring in 3 steps</h2>
      <p>From install to live scoring in under 2 minutes.</p>
    </div>
    <div class="steps">
      <div class="step">
        <div class="num">1</div>
        <div class="t">Get it &amp; Sign up</div>
        <div class="d">{step1}</div>
      </div>
      <div class="step">
        <div class="num">2</div>
        <div class="t">Create your match</div>
        <div class="d">Pick teams, set overs, choose format (T20, ODI, custom). Add players from your saved squads or create new ones.</div>
      </div>
      <div class="step">
        <div class="num">3</div>
        <div class="t">Score live</div>
        <div class="d">Tap each delivery. Friends watch the match live on their phones. Scorecard &amp; stats update instantly.</div>
      </div>
    </div>
  </section>
</div>

<!-- Who it's for -->
<div class="wrap">
  <section class="sec" id="who">
    <div class="sec-head">
      <span class="eyebrow">Built for</span>
      <h2>Made for every cricketer</h2>
      <p>Whether it&rsquo;s a weekend gully match or a 30-team inter-society tournament &mdash; CRIXONE scales with you.</p>
    </div>
    <div class="who">
      <div class="w"><div class="ic">&#127968;</div><div class="t">Gully Cricket</div><div class="d">Score your weekend friends&rsquo; match</div></div>
      <div class="w"><div class="ic">&#127942;</div><div class="t">Club Leagues</div><div class="d">Full season, points table, NRR</div></div>
      <div class="w"><div class="ic">&#127979;</div><div class="t">Schools &amp; Colleges</div><div class="d">Inter-house &amp; campus tournaments</div></div>
      <div class="w"><div class="ic">&#127959;</div><div class="t">Corporate Leagues</div><div class="d">Office and society matches</div></div>
    </div>
  </section>
</div>

<!-- FAQ -->
<div class="wrap">
  <section class="sec" id="faq">
    <div class="sec-head">
      <span class="eyebrow">FAQ</span>
      <h2>Common questions</h2>
    </div>
    <div class="faq">
      <div class="q">
        <div class="t">Is CRIXONE free?</div>
        <div class="a">Yes &mdash; completely free. No ads, no subscriptions, no hidden costs.</div>
      </div>
      <div class="q">
        <div class="t">Is it available on iOS?</div>
        <div class="a">Currently Android only. iOS version is on the roadmap &mdash; stay tuned.</div>
      </div>
      <div class="q">
        <div class="t">Can friends watch my match live?</div>
        <div class="a">Yes. Share a match link and anyone can follow the score ball-by-ball in real time &mdash; in the app or right in their browser, no install or scoring access needed.</div>
      </div>
      <div class="q">
        <div class="t">Can I run a full tournament?</div>
        <div class="a">Absolutely. Create tournaments with league stages, groups, knockouts, automatic standings, NRR, Orange Cap and Purple Cap rankings.</div>
      </div>
      <div class="q">
        <div class="t">Is my data safe?</div>
        <div class="a">Yes. All connections use HTTPS encryption. Your account is protected by OTP verification, and we never sell your data.</div>
      </div>
      <div class="q">
        <div class="t">{faq_q}</div>
        <div class="a">{faq_a}</div>
      </div>
    </div>
  </section>
</div>

<!-- What's new CTA -->
<div class="wrap">
  <div class="new">
    <div class="tag">What&rsquo;s new</div>
    <h3>Version {v} is here</h3>
    <p>{notes}</p>
    <a href="{store_url}">{get_label}</a>
  </div>
</div>

<!-- Footer -->
<div class="wrap">
  <footer class="foot">
    <div class="brand-sm">CRIXONE</div>
    <div class="copy">&copy; 2026 CRIXONE &middot; Score &middot; Track &middot; Win</div>
    <div class="links">
      <a href="#features">Features</a>
      <a href="#how">How it works</a>
      <a href="#faq">FAQ</a>
      <a href="/privacy">Privacy</a>
      <a href="/terms">Terms</a>
      <a href="{store_url}">{get_label}</a>
    </div>
  </footer>
</div>

</body>
</html>""")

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
def sitemap_xml(request: Request):
    from fastapi.responses import Response
    from src.app.api.config import PUBLIC_BASE_URL, WEB_APP_URL
    base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    urls = [f"{base}/", f"{base}/privacy", f"{base}/terms"]
    if WEB_APP_URL:
        urls += [f"{WEB_APP_URL}/login", f"{WEB_APP_URL}/register"]
    body = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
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
