"""
Share / Deep Link Router
========================
1. /share/*                — Deep link redirect pages (open app or Google Play)
2. /api/app/version        — Version check API (app calls on launch)
3. /.well-known/assetlinks.json — Android App Links verification

Flow for shared link:
  User clicks  https://server/share/match/42
     |
     +--> App installed  --> Opens directly via Android App Links
     |
     +--> App NOT installed  --> Branded HTML page:
          - Shows match info (OG tags for WhatsApp/Telegram previews)
          - "Get it on Google Play" button
          - "Open in App" fallback button
"""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from src.app.api.config import (
    APP_SCHEME, APP_PACKAGE_NAME, APP_SHA256_FINGERPRINT, PUBLIC_BASE_URL, WEB_APP_URL,
    get_app_version_info, get_store_url,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter()


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _get_download_url(request: Request) -> str:
    return get_store_url()


# ─── App Version API ─────────────────────────────────────────────────────────

@router.get("/api/app/version")
async def app_version(request: Request):
    """Version check API — the app calls this on launch to check for updates.

    Reads from backend/releases/version.json (live, no restart needed).

    Response:
      latest_version: "1.2.0"
      latest_version_code: 3
      min_version: "1.0.0"       (force update if app version < this)
      release_notes: "..."
      download_url: "https://..."
      update_available: true/false  (caller sends ?current=1.0.0)
      force_update: true/false
    """
    info = get_app_version_info()
    current = request.query_params.get("current", "")
    download_url = _get_download_url(request)

    update_available = False
    force_update = False
    if current:
        try:
            current_parts = [int(x) for x in current.split(".")]
            latest_parts = [int(x) for x in info["latest_version"].split(".")]
            min_parts = [int(x) for x in info["min_version"].split(".")]
            update_available = current_parts < latest_parts
            force_update = current_parts < min_parts
        except (ValueError, AttributeError):
            pass

    return {
        "latest_version": info["latest_version"],
        "latest_version_code": info["latest_version_code"],
        "min_version": info["min_version"],
        "release_notes": info["release_notes"],
        "download_url": download_url,
        "update_available": update_available,
        "force_update": force_update,
    }


# ─── Branded HTML template ───────────────────────────────────────────────────

def _build_redirect_html(
    title: str,
    description: str,
    deep_link_path: str,
    download_url: str,
    og_image: str = "",
) -> str:
    """Build an HTML page that opens the app or shows download/update page."""
    # Escape all DB-derived values before they hit HTML / meta attributes —
    # team & tournament names are user-controlled and would otherwise allow
    # stored XSS on the public /share/* pages.
    import html as _html
    title = _html.escape(title or "")
    description = _html.escape(description or "")
    og_image = _html.escape(og_image or f"{PUBLIC_BASE_URL}/logo.png", quote=True)
    if WEB_APP_URL:
        web_url = _html.escape(f"{WEB_APP_URL}/{deep_link_path}", quote=True)
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{title} - CRIXONE</title>
  <meta property="og:title" content="{title}"/>
  <meta property="og:description" content="{description}"/>
  <meta property="og:type" content="website"/>
  <meta property="og:image" content="{og_image}"/>
  <meta property="og:site_name" content="CRIXONE"/>
  <meta name="twitter:card" content="summary"/>
  <meta http-equiv="refresh" content="0;url={web_url}"/>
</head>
<body style="background:#0D0D0D;color:#fff;font-family:sans-serif;text-align:center;padding-top:40vh">
  <a href="{web_url}" style="color:#42A5F5">Open {title} on CRIXONE</a>
  <script>window.location.replace("{web_url}");</script>
</body>
</html>"""
    intent_uri = (
        f"intent://{deep_link_path}"
        f"#Intent;scheme={APP_SCHEME};package={APP_PACKAGE_NAME};end"
    )
    scheme_uri = f"{APP_SCHEME}://{deep_link_path}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{title} - CRIXONE</title>
  <meta name="theme-color" content="#010006"/>
  <link rel="icon" type="image/png" href="/favicon.png"/>

  <!-- Open Graph for rich link previews (WhatsApp, Telegram, etc.) -->
  <meta property="og:title" content="{title}"/>
  <meta property="og:description" content="{description}"/>
  <meta property="og:type" content="website"/>
  <meta property="og:image" content="{og_image or ''}"/>
  <meta property="og:site_name" content="CRIXONE"/>

  <meta name="twitter:card" content="summary"/>
  <meta name="twitter:title" content="{title}"/>
  <meta name="twitter:description" content="{description}"/>

  <style>
    * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      background:
        radial-gradient(1200px 600px at 50% -10%, rgba(30,136,229,0.18) 0%, transparent 60%),
        linear-gradient(160deg, #0A1628 0%, #0D0D0D 60%, #0A1628 100%);
      color: #fff;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      -webkit-font-smoothing: antialiased;
    }}
    .card {{
      text-align: center;
      padding: 44px 26px;
      max-width: 400px;
      width: 92%;
    }}
    .logo {{
      width: 92px; height: 92px;
      border-radius: 22px;
      object-fit: cover;
      margin: 0 auto 26px;
      display: block;
      box-shadow: 0 12px 40px rgba(30,136,229,0.35);
    }}
    h1 {{ font-size: 23px; font-weight: 800; letter-spacing: -0.4px; margin-bottom: 10px; }}
    .subtitle {{ font-size: 14.5px; color: #93A4BC; margin-bottom: 30px; line-height: 1.55; }}
    .play-btn {{
      display: inline-flex; align-items: center; gap: 12px;
      background: #fff; color: #0A1628;
      padding: 13px 26px; border-radius: 14px;
      font-weight: 700; text-decoration: none;
      width: 100%; max-width: 280px; justify-content: center;
      box-shadow: 0 10px 30px rgba(0,0,0,0.35);
      transition: transform 0.15s, box-shadow 0.15s;
    }}
    .play-btn:hover {{ transform: translateY(-2px); box-shadow: 0 14px 36px rgba(30,136,229,0.35); }}
    .play-btn svg {{ width: 24px; height: 24px; }}
    .play-btn .l1 {{ font-size: 10px; font-weight: 600; letter-spacing: 0.5px; opacity: 0.7; display: block; text-transform: uppercase; text-align: left; line-height: 1; }}
    .play-btn .l2 {{ font-size: 17px; font-weight: 800; display: block; text-align: left; line-height: 1.2; }}
    .btn-secondary {{
      display: inline-block; margin-top: 14px;
      background: rgba(255,255,255,0.06); color: #93A4BC;
      border: 1px solid rgba(255,255,255,0.12);
      padding: 12px 32px; border-radius: 12px;
      font-size: 14px; font-weight: 600; text-decoration: none;
      width: 100%; max-width: 280px;
      transition: border-color 0.15s, color 0.15s;
    }}
    .btn-secondary:hover {{ border-color: rgba(66,165,245,0.5); color: #fff; }}
    .spinner {{
      border: 3px solid rgba(255,255,255,0.12);
      border-top-color: #42A5F5;
      border-radius: 50%;
      width: 34px; height: 34px;
      animation: spin 0.8s linear infinite;
      margin: 0 auto 16px;
    }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    #opening {{ margin-bottom: 24px; }}
    #fallback {{ display: none; }}
    .footer {{ font-size: 11.5px; color: #4A5D78; margin-top: 30px; line-height: 1.5; }}
  </style>
</head>
<body>
  <div class="card">
    <img class="logo" src="/logo.png" alt="CRIXONE"/>

    <div id="opening">
      <div class="spinner"></div>
      <p class="subtitle">Opening CRIXONE...</p>
    </div>

    <div id="fallback">
      <h1>{title}</h1>
      <p class="subtitle">{description}</p>

      <a href="{download_url}" class="play-btn" id="downloadBtn">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path fill="#EA4335" d="M3.6 2.2 13 11.6l-2.7 2.7L3.6 21.8c-.4-.2-.6-.6-.6-1.1V3.3c0-.5.2-.9.6-1.1z" opacity="0"/>
          <path fill="#00C4B3" d="M3.9 2.05 14.3 12 3.9 21.95a1.2 1.2 0 0 1-.6-1.05V3.1c0-.45.24-.84.6-1.05z"/>
          <path fill="#FFCE3D" d="M17.9 8.55 14.3 12l3.6 3.45 3-1.72c.86-.5.86-1.96 0-2.46l-3-1.72z"/>
          <path fill="#EA4335" d="M3.9 2.05c.2-.12.45-.16.72 0L18 9.35 15.1 11 4.3 3.1a1.6 1.6 0 0 0-.4-1.05z"/>
          <path fill="#3BCCFF" d="M4.3 20.9 15.1 13l2.9 1.65-13.38 7.3c-.27.16-.52.12-.72 0 .25-.28.4-.65.4-1.05z"/>
        </svg>
        <span><span class="l1">Get it on</span><span class="l2">Google Play</span></span>
      </a>
      <a href="{scheme_uri}" class="btn-secondary">Open in App</a>

      <p class="footer">CRIXONE &mdash; Live cricket scoring, tournaments &amp; stats</p>
    </div>
  </div>

  <script>
    var intentUri = "{intent_uri}";
    var schemeUri = "{scheme_uri}";
    var isAndroid = /android/i.test(navigator.userAgent);

    if (isAndroid) {{
      window.location.href = intentUri;
    }} else {{
      window.location.href = schemeUri;
    }}

    setTimeout(function() {{
      document.getElementById('opening').style.display = 'none';
      document.getElementById('fallback').style.display = 'block';
    }}, 1500);
  </script>
</body>
</html>"""


# ─── Share routes ─────────────────────────────────────────────────────────────

@router.get("/share/match/{match_id}", response_class=HTMLResponse)
async def share_match(request: Request, match_id: int):
    title = f"Match #{match_id}"
    description = "Tap to view live score, scorecard & ball-by-ball commentary on CRIXONE"
    try:
        from src.database.postgres.db import db
        async with db.AsyncSessionLocal() as session:
            from src.database.postgres.repositories.match_repository import MatchRepository
            from src.database.postgres.schemas.team_schema import TeamSchema
            match = await MatchRepository.get_by_id(session, match_id)
            if match:
                ta = tb = None
                if match.team_a_id:
                    ta = await session.get(TeamSchema, match.team_a_id)
                if match.team_b_id:
                    tb = await session.get(TeamSchema, match.team_b_id)
                ta_name = ta.name if ta else "Team A"
                tb_name = tb.name if tb else "Team B"
                title = f"{ta_name} vs {tb_name}"
                if match.result_summary:
                    description = match.result_summary
                elif match.status == "live":
                    description = "LIVE now! Tap to watch ball-by-ball"
                else:
                    description = f"{match.overs}-over match on CRIXONE"
    except Exception as _e:
        logger.warning('Non-critical cache/invalidation failed', extra={'extra_data': {'error': str(_e)}})

    return _build_redirect_html(
        title=title,
        description=description,
        deep_link_path=f"match/{match_id}",
        download_url=_get_download_url(request),
    )


@router.get("/share/match/{match_id}/scorecard", response_class=HTMLResponse)
async def share_scorecard(request: Request, match_id: int):
    title = f"Scorecard - Match #{match_id}"
    description = "View full scorecard with batting, bowling & fall of wickets"
    try:
        from src.database.postgres.db import db
        async with db.AsyncSessionLocal() as session:
            from src.database.postgres.repositories.match_repository import MatchRepository
            from src.database.postgres.schemas.team_schema import TeamSchema
            match = await MatchRepository.get_by_id(session, match_id)
            if match:
                ta = tb = None
                if match.team_a_id:
                    ta = await session.get(TeamSchema, match.team_a_id)
                if match.team_b_id:
                    tb = await session.get(TeamSchema, match.team_b_id)
                ta_name = ta.name if ta else "Team A"
                tb_name = tb.name if tb else "Team B"
                title = f"{ta_name} vs {tb_name} - Scorecard"
    except Exception as _e:
        logger.warning('Non-critical cache/invalidation failed', extra={'extra_data': {'error': str(_e)}})

    return _build_redirect_html(
        title=title,
        description=description,
        deep_link_path=f"match/{match_id}/scorecard",
        download_url=_get_download_url(request),
    )


@router.get("/share/tournament/{tournament_id}", response_class=HTMLResponse)
async def share_tournament(request: Request, tournament_id: int):
    title = f"Tournament #{tournament_id}"
    description = "View standings, fixtures & results on CRIXONE"
    try:
        from src.database.postgres.db import db
        async with db.AsyncSessionLocal() as session:
            from src.database.postgres.repositories.tournament_repository import TournamentRepository
            t = await TournamentRepository.get_by_id(session, tournament_id)
            if t:
                title = t.name or title
                description = f"{t.name} - View standings, fixtures & results"
    except Exception as _e:
        logger.warning('Non-critical cache/invalidation failed', extra={'extra_data': {'error': str(_e)}})

    return _build_redirect_html(
        title=title,
        description=description,
        deep_link_path=f"tournament/{tournament_id}",
        download_url=_get_download_url(request),
    )


@router.get("/share/team/{team_id}", response_class=HTMLResponse)
async def share_team(request: Request, team_id: int):
    return _build_redirect_html(
        title="Team Profile",
        description="View team roster, stats & match history on CRIXONE",
        deep_link_path=f"team/{team_id}",
        download_url=_get_download_url(request),
    )


@router.get("/share/player/{player_id}", response_class=HTMLResponse)
async def share_player(request: Request, player_id: int):
    return _build_redirect_html(
        title="Player Profile",
        description="View batting & bowling stats on CRIXONE",
        deep_link_path=f"player/{player_id}",
        download_url=_get_download_url(request),
    )


def _code_of(slug: str) -> str:
    return slug.rsplit("-", 1)[-1].upper()[:10]


async def _id_by_code(schema, column, slug: str):
    from sqlalchemy import select
    from src.database.postgres.db import db
    async with db.AsyncSessionLocal() as session:
        found = (await session.execute(select(schema.id).where(column == _code_of(slug)))).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=404, detail="Link not found")
    return found


@router.get("/m/{slug}", response_class=HTMLResponse)
async def share_match_by_code(request: Request, slug: str):
    from src.database.postgres.schemas.match_schema import MatchSchema
    return await share_match(request, await _id_by_code(MatchSchema, MatchSchema.match_code, slug))


@router.get("/m/{slug}/scorecard", response_class=HTMLResponse)
async def share_scorecard_by_code(request: Request, slug: str):
    from src.database.postgres.schemas.match_schema import MatchSchema
    return await share_scorecard(request, await _id_by_code(MatchSchema, MatchSchema.match_code, slug))


@router.get("/t/{slug}", response_class=HTMLResponse)
async def share_tournament_by_code(request: Request, slug: str):
    from src.database.postgres.schemas.tournament_schema import TournamentSchema
    return await share_tournament(request, await _id_by_code(TournamentSchema, TournamentSchema.tournament_code, slug))


# ─── Android App Links verification ──────────────────────────────────────────

@router.get("/.well-known/assetlinks.json")
async def assetlinks():
    """Android App Links verification (Digital Asset Links).

    APP_SHA256_FINGERPRINT may hold MULTIPLE comma-separated SHA-256 cert
    fingerprints — list ALL keys that sign installs that should auto-open links:
      • Play app-signing key  (Play Console → Setup → App integrity → App signing)
      • Upload key            (`eas credentials --platform android`)
    Listing both lets internal-test/upload-signed builds AND Play-signed installs
    verify during the rollout window.
    """
    fingerprints = [f.strip() for f in (APP_SHA256_FINGERPRINT or "").split(",") if f.strip()]
    return JSONResponse(
        content=[{
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": APP_PACKAGE_NAME,
                "sha256_cert_fingerprints": fingerprints,
            },
        }],
        headers={"Content-Type": "application/json"},
    )
