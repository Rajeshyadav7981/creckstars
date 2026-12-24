import os

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from src.app.api.config import PUBLIC_BASE_URL, WEB_APP_URL

router = APIRouter(include_in_schema=False)

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pages")

PAGES = {
    "about": ("About CRIXONE", "Why CRIXONE exists and what it does for local cricket."),
    "contact": ("Contact us", "How to reach the CRIXONE team for help, feedback and account requests."),
    "guides": ("Cricket guides", "Plain-language guides to scoring, tournament formats and net run rate."),
    "guides/how-to-score-a-cricket-match": (
        "How to score a cricket match",
        "A step-by-step guide to scoring a cricket match ball by ball: runs, extras, wickets, overs and the scorecard.",
    ),
    "guides/tournament-formats": (
        "Cricket tournament formats explained",
        "League, group and knockout formats compared, with match counts and advice on choosing one for a local tournament.",
    ),
    "guides/net-run-rate": (
        "Net run rate explained",
        "What net run rate is, how to calculate it with a worked example, and how it decides a points table.",
    ),
}

_CSS = """
:root{--blue:#1E88E5;--blue-d:#1565C0;--sky:#42A5F5;--ink:#0B1B33;--body:#3D4F68;--muted:#6B7C95;--bg:#F4F9FF;--line:rgba(30,136,229,.16);--tint:rgba(30,136,229,.07)}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color:var(--body);background:linear-gradient(180deg,#FFFFFF 0%,#F4F9FF 45%,#EEF6FF 100%) fixed;line-height:1.7;-webkit-font-smoothing:antialiased}
a{color:var(--blue-d);text-decoration:none}
a:hover{color:var(--blue)}
.wrap{max-width:780px;margin:0 auto;padding:0 22px}
header{position:sticky;top:0;z-index:5;background:rgba(255,255,255,.82);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.nav{display:flex;align-items:center;justify-content:space-between;height:64px;gap:16px}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:18px;color:var(--ink)}
.brand img{width:34px;height:34px;border-radius:10px}
.links{display:flex;align-items:center;gap:16px;font-size:14.5px;font-weight:600}
.links a{color:var(--body)}
.cta{background:linear-gradient(135deg,var(--sky),var(--blue) 55%,var(--blue-d));color:#fff!important;padding:9px 18px;border-radius:999px;font-weight:700;white-space:nowrap}
main{padding:44px 0 20px}
.crumb{font-size:13px;color:var(--muted);margin-bottom:12px}
h1{font-size:34px;line-height:1.15;color:var(--ink);letter-spacing:-.02em;margin-bottom:14px}
.lead{font-size:18px;color:var(--body);margin-bottom:8px}
h2{font-size:22px;color:var(--ink);margin:34px 0 10px;letter-spacing:-.01em}
h3{font-size:17px;color:var(--ink);margin:22px 0 6px}
p{margin:0 0 14px}
ul,ol{margin:0 0 16px 22px}
li{margin-bottom:6px}
table{width:100%;border-collapse:collapse;margin:8px 0 20px;font-size:15px;background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--line)}
th{background:var(--tint);color:var(--ink);font-size:13px}
tr:last-child td{border-bottom:0}
.box{background:#fff;border:1px solid var(--line);border-radius:16px;padding:18px 20px;margin:18px 0}
.cards{display:grid;gap:14px;margin-top:18px}
.cards a{display:block;background:#fff;border:1px solid var(--line);border-radius:16px;padding:18px 20px;color:var(--body)}
.cards a strong{display:block;color:var(--ink);font-size:17px;margin-bottom:4px}
.band{margin:40px 0 0;background:linear-gradient(135deg,var(--sky),var(--blue) 55%,var(--blue-d));border-radius:18px;padding:26px 24px;color:#fff}
.band h2{color:#fff;margin:0 0 6px}
.band p{margin:0 0 16px;color:rgba(255,255,255,.9)}
.band a{display:inline-block;background:#fff;color:var(--blue-d);font-weight:700;padding:11px 22px;border-radius:999px}
footer{margin-top:56px;border-top:1px solid var(--line);padding:22px 0 34px;font-size:13.5px;color:var(--muted)}
footer a{color:var(--body);margin-right:16px;display:inline-block;margin-bottom:6px}
.num{text-align:right;white-space:nowrap}.sub{display:block;font-size:12.5px;color:var(--muted)}.scroll{overflow-x:auto}
@media(max-width:560px){h1{font-size:27px}.links a:not(.cta){display:none}th,td{padding:8px 8px}}
"""

ADSENSE_TAG = (
    '<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js'
    '?client=ca-pub-4742630011744735" crossorigin="anonymous"></script>'
)


def shell(title: str, desc: str, path: str, body: str, crumb: str = "", head: str = "") -> str:
    start = f"{WEB_APP_URL}/register" if WEB_APP_URL else "/"
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/>'
        '<meta name="viewport" content="width=device-width,initial-scale=1"/>'
        f"<title>{title} &mdash; CRIXONE</title>"
        f'<meta name="description" content="{desc}"/>'
        f'<link rel="canonical" href="{PUBLIC_BASE_URL}/{path}"/>'
        f'<meta property="og:title" content="{title}"/><meta property="og:description" content="{desc}"/>'
        f'<meta property="og:url" content="{PUBLIC_BASE_URL}/{path}"/><meta property="og:image" content="{PUBLIC_BASE_URL}/logo.png"/>'
        '<meta property="og:site_name" content="CRIXONE"/><meta property="og:type" content="website"/>'
        '<meta name="theme-color" content="#F4F9FF"/>'
        '<link rel="icon" type="image/png" href="/favicon.png"/>'
        f"<style>{_CSS}</style>{ADSENSE_TAG}{head}</head><body>"
        '<header><div class="wrap nav"><a href="/" class="brand"><img src="/logo.png" alt="CRIXONE logo" width="34" height="34"/>CRIXONE</a>'
        '<nav class="links"><a href="/live">Live scores</a><a href="/upcoming">Upcoming</a><a href="/matches">Results</a>'
        '<a href="/tournaments">Tournaments</a><a href="/guides">Guides</a>'
        f'<a class="cta" href="{start}">Start scoring</a></nav></div></header>'
        f'<main><div class="wrap">{crumb}<h1>{title}</h1>{body}'
        '<div class="band"><h2>Score your next match on CRIXONE</h2>'
        "<p>Free ball-by-ball scoring, scorecards and tournament tables in any browser.</p>"
        f'<a href="{start}">Start scoring free</a></div></div></main>'
        '<footer><div class="wrap"><a href="/">Home</a><a href="/live">Live scores</a><a href="/upcoming">Upcoming matches</a>'
        '<a href="/matches">Results</a><a href="/tournaments">Tournaments</a>'
        '<a href="/guides">Guides</a><a href="/about">About</a>'
        '<a href="/contact">Contact</a><a href="/privacy">Privacy policy</a><a href="/terms">Terms of use</a>'
        "<div>&copy; 2026 CRIXONE. All rights reserved.</div></div></footer></body></html>"
    )


def _render(slug: str) -> str:
    title, desc = PAGES[slug]
    with open(os.path.join(_DIR, slug.split("/")[-1] + ".html"), encoding="utf-8") as fh:
        body = fh.read()
    crumb = '<div class="crumb"><a href="/">Home</a> &rsaquo; <a href="/guides">Guides</a></div>' if "/" in slug else ""
    return shell(title, desc, slug, body, crumb)


def _page(slug: str):
    def handler():
        return HTMLResponse(_render(slug))
    return handler


for _slug in PAGES:
    router.add_api_route("/" + _slug, _page(_slug), methods=["GET"], response_class=HTMLResponse)
