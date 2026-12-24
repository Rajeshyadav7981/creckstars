import html
import json
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from src.app.api.config import PUBLIC_BASE_URL, WEB_APP_URL
from src.app.api.site_pages import shell
from src.database.postgres.db import db
from src.database.postgres.schemas.innings_schema import InningsSchema
from src.database.postgres.schemas.match_schema import MatchSchema
from src.database.postgres.schemas.team_schema import TeamSchema
from src.database.postgres.schemas.tournament_schema import TournamentSchema
from src.database.redis.match_cache import MatchCache

router = APIRouter(include_in_schema=False)

esc = html.escape
PLAYED = ("live", "completed")
PAGE_TTL = 60
LIST_LIMIT = 5000
MIN_OVERS = 4


def slugify(text) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:60].strip("-")
    return "" if slug == "vs" else slug


def match_path(team_a, team_b, code) -> str:
    return "matches/" + "-".join(p for p in (slugify(f"{team_a} vs {team_b}"), code) if p)


def tournament_path(name, code) -> str:
    return "tournaments/" + "-".join(p for p in (slugify(name), code) if p)


def _code(slug: str) -> str:
    return slug.rsplit("-", 1)[-1].upper()[:10]


def _score(runs, wickets, overs) -> str:
    return "" if runs is None else f"{runs}/{wickets or 0} ({overs or 0} ov)"


def _table(head, rows) -> str:
    th = "".join(f'<th class="num">{h[1:]}</th>' if h.startswith(">") else f"<th>{h}</th>" for h in head)
    return f'<div class="scroll"><table><tr>{th}</tr>{"".join(rows)}</table></div>'


def _num(value) -> str:
    return f'<td class="num">{value if value is not None else "-"}</td>'


def _ld(event: dict, trail) -> str:
    event.setdefault("eventStatus", "https://schema.org/EventScheduled")
    event.setdefault("image", f"{PUBLIC_BASE_URL}/logo.png")
    if event["competitor"]:
        event["performer"] = event["competitor"]
    event.setdefault("organizer", {"@type": "Organization", "name": "CRIXONE", "url": PUBLIC_BASE_URL})
    event["organizer"].setdefault("url", event["url"])
    crumbs = {
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": name, "item": f"{PUBLIC_BASE_URL}/{path}"}
            for i, (name, path) in enumerate(trail)
        ],
    }
    return "".join(
        '<script type="application/ld+json">' + json.dumps(d).replace("<", "\\u003c") + "</script>" for d in (event, crumbs)
    )


def _clip(text: str, size: int = 155) -> str:
    return text if len(text) <= size else text[:size - 1].rsplit(" ", 1)[0] + "…"


async def _cached_page(key: str, build):
    hit = await MatchCache.get_generic(key)
    if hit:
        return HTMLResponse(hit)
    page = await build()
    await MatchCache.set_generic(key, page, ttl=PAGE_TTL)
    return HTMLResponse(page)


async def played_matches(session, limit=LIST_LIMIT):
    team_a, team_b = aliased(TeamSchema), aliased(TeamSchema)
    bowled = (
        select(InningsSchema.match_id).group_by(InningsSchema.match_id)
        .having(func.sum(InningsSchema.total_overs) >= MIN_OVERS)
    )
    rows = await session.execute(
        select(MatchSchema.match_code, team_a.name, team_b.name, MatchSchema.result_summary,
               MatchSchema.status, MatchSchema.match_date, MatchSchema.updated_at)
        .join(team_a, team_a.id == MatchSchema.team_a_id)
        .join(team_b, team_b.id == MatchSchema.team_b_id)
        .where(MatchSchema.status.in_(PLAYED), MatchSchema.match_code.isnot(None), MatchSchema.id.in_(bowled))
        .order_by(MatchSchema.id.desc()).limit(limit)
    )
    return rows.all()


async def scheduled_matches(session, statuses, limit=100):
    team_a, team_b = aliased(TeamSchema), aliased(TeamSchema)
    rows = await session.execute(
        select(MatchSchema.match_code, team_a.name, team_b.name, MatchSchema.match_date, MatchSchema.time_slot,
               MatchSchema.overs, TournamentSchema.name, TournamentSchema.tournament_code)
        .join(team_a, team_a.id == MatchSchema.team_a_id)
        .join(team_b, team_b.id == MatchSchema.team_b_id)
        .outerjoin(TournamentSchema, TournamentSchema.id == MatchSchema.tournament_id)
        .where(MatchSchema.status.in_(statuses), MatchSchema.match_code.isnot(None))
        .order_by(MatchSchema.match_date.asc().nulls_last(), MatchSchema.id.desc()).limit(limit)
    )
    return rows.all()


def _schedule_rows(rows, link: bool):
    out = []
    for code, a, b, date, slot, overs, cup, cup_code in rows:
        label = esc(f"{a} vs {b}")
        if link:
            label = f'<a href="/{match_path(a, b, code)}">{label}</a>'
        cup_link = f'<a href="/{tournament_path(cup, cup_code)}">{esc(cup)}</a>' if cup and cup_code else ""
        when = " ".join(p for p in (date.strftime("%d %B %Y") if date else "", esc(slot or "")) if p)
        out.append(f'<tr><td>{label}<span class="sub">{overs} overs a side</span></td><td>{cup_link}<span class="sub">{when}</span></td></tr>')
    return out


_MORE = ('<p>See <a href="/matches">recent match results</a>, <a href="/tournaments">tournaments</a> '
         'or <a href="/upcoming">upcoming matches</a>.</p>')


async def listed_tournaments(session, limit=LIST_LIMIT):
    rows = await session.execute(
        select(TournamentSchema.tournament_code, TournamentSchema.name, TournamentSchema.location,
               TournamentSchema.status, TournamentSchema.updated_at)
        .where(TournamentSchema.tournament_code.isnot(None))
        .order_by(TournamentSchema.id.desc()).limit(limit)
    )
    return rows.all()


async def sitemap_paths():
    cached = await MatchCache.get_generic("page:sitemap")
    if cached:
        return cached
    async with db.AsyncSessionLocal() as session:
        day = lambda stamp: stamp.date().isoformat() if stamp else None
        paths = [("live", None), ("upcoming", None), ("matches", None), ("tournaments", None)]
        paths += [(tournament_path(r[1], r[0]), day(r[4])) for r in await listed_tournaments(session)]
        paths += [(match_path(r[1], r[2], r[0]), day(r[6])) for r in await played_matches(session)]
    await MatchCache.set_generic("page:sitemap", paths, ttl=600)
    return paths


def _innings_html(inn) -> str:
    batting = [
        f'<tr><td>{esc(b["player_name"])}<span class="sub">{esc(b["how_out"] or ("" if b["is_out"] else "not out"))}</span></td>'
        f'{_num(b["runs"])}{_num(b["balls_faced"])}{_num(b["fours"])}{_num(b["sixes"])}{_num(b["strike_rate"])}</tr>'
        for b in inn["batting"]
    ]
    bowling = [
        f'<tr><td>{esc(b["player_name"])}</td>{_num(b["overs_bowled"])}{_num(b["maidens"])}'
        f'{_num(b["runs_conceded"])}{_num(b["wickets"])}{_num(b["economy_rate"])}</tr>'
        for b in inn["bowling"]
    ]
    fow = ", ".join(
        f'{f["runs_at_fall"]}-{f["wicket_number"]} ({esc(f["player_name"])}, {f["overs_at_fall"]} ov)'
        for f in inn["fall_of_wickets"]
    )
    name = esc(inn["batting_team_name"]) + (" (Super over)" if inn["is_super_over"] else "")
    out = f'<h2>{name}: {_score(inn["total_runs"], inn["total_wickets"], inn["total_overs"])}</h2>'
    if batting:
        out += _table(["Batter", ">R", ">B", ">4s", ">6s", ">SR"], batting)
    out += f'<p>Extras: {inn["total_extras"] or 0}</p>'
    if bowling:
        out += f'<h3>Bowling: {esc(inn["bowling_team_name"])}</h3>' + _table(["Bowler", ">O", ">M", ">R", ">W", ">Econ"], bowling)
    if fow:
        out += f"<p><strong>Fall of wickets:</strong> {fow}</p>"
    return out


async def _match_page(match_id: int) -> str:
    from src.services.scorecard_service import ScorecardService
    async with db.AsyncSessionLocal() as session:
        card = await ScorecardService.get_full_scorecard(session, match_id)
        match = await session.get(MatchSchema, match_id)
        tournament = await session.get(TournamentSchema, match.tournament_id) if match.tournament_id else None
    team_a, team_b = card["team_a_name"] or "Team A", card["team_b_name"] or "Team B"
    path = match_path(team_a, team_b, match.match_code)
    title = esc(f"{team_a} vs {team_b} scorecard")
    innings = card["innings"]
    status = {"live": "Live now", "completed": "Completed", "abandoned": "Abandoned"}.get(match.status, "Upcoming")
    summary = card["result"] or status
    scores = "; ".join(
        f'{i["batting_team_name"]} {_score(i["total_runs"], i["total_wickets"], i["total_overs"])}' for i in innings
    )
    desc = esc(_clip(". ".join(p for p in (summary, scores, f"{match.overs}-over match on CRIXONE") if p)), quote=True)
    facts = [status, f"{match.overs} overs a side"]
    if match.match_date:
        facts.append(match.match_date.strftime("%d %B %Y"))
    crumb = '<div class="crumb"><a href="/">Home</a> &rsaquo; <a href="/matches">Matches</a>'
    if tournament and tournament.tournament_code:
        link = f'<a href="/{tournament_path(tournament.name, tournament.tournament_code)}">{esc(tournament.name)}</a>'
        crumb += f" &rsaquo; {link}"
        facts.append(link)
    crumb += "</div>"
    body = f'<p class="lead">{esc(summary)}</p><p>{" &middot; ".join(facts)}</p>'
    body += "".join(_innings_html(i) for i in innings) or "<p>Scoring has not started for this match yet.</p>"
    if WEB_APP_URL:
        body += (f'<div class="box"><a href="{WEB_APP_URL}/match/{match_id}"><strong>Open this match in the CRIXONE app</strong></a>'
                 "<br/>Ball-by-ball commentary, partnerships and live updates.</div>")
    event = {
        "@context": "https://schema.org", "@type": "SportsEvent", "sport": "Cricket",
        "name": f"{team_a} vs {team_b}", "url": f"{PUBLIC_BASE_URL}/{path}", "description": summary,
        "competitor": [{"@type": "SportsTeam", "name": team_a}, {"@type": "SportsTeam", "name": team_b}],
        "eventStatus": "https://schema.org/EventCancelled" if match.status == "abandoned" else "https://schema.org/EventScheduled",
    }
    if match.match_date:
        event["startDate"] = match.match_date.isoformat()
    if tournament:
        event["superEvent"] = {"@type": "SportsEvent", "name": tournament.name}
        if tournament.location:
            event["location"] = {"@type": "Place", "name": tournament.location, "address": tournament.location}
    trail = [("Home", ""), ("Matches", "matches")]
    if tournament and tournament.tournament_code:
        trail.append((tournament.name, tournament_path(tournament.name, tournament.tournament_code)))
    head = _ld(event, trail + [(f"{team_a} vs {team_b}", path)])
    if sum(i["total_overs"] or 0 for i in innings) < MIN_OVERS:
        head += '<meta name="robots" content="noindex"/>'
    return shell(title, desc, path, body, crumb, head)


async def _tournament_page(tournament_id: int) -> str:
    from src.app.api.routers.tournament_router import _build_tournament_response
    from src.services.tournament_service import TournamentService
    async with db.AsyncSessionLocal() as session:
        data = await _build_tournament_response(session, tournament_id)
        standings = await TournamentService.get_standings(session, tournament_id)
    t = data["tournament"]
    teams = {team["id"]: team["name"] for team in data["teams"]}
    path = tournament_path(t["name"], t["tournament_code"])
    status = {"completed": "Completed", "live": "Live", "in_progress": "In progress"}.get(t["status"], "Upcoming")
    facts = [status, f'{t["overs_per_match"]} overs a side', f'{(t["ball_type"] or "tennis").title()} ball', f'{len(teams)} teams']
    if t["location"]:
        facts.append(t["location"])
    if t["start_date"]:
        facts.append(t["start_date"] + (f' to {t["end_date"]}' if t["end_date"] else ""))
    body = f'<p class="lead">{" &middot; ".join(esc(f) for f in facts)}</p>'
    if t["organizer_name"]:
        body += f'<p>Organised by {esc(t["organizer_name"])}</p>'
    if standings:
        rows = [
            f'<tr><td>{esc(s["team_name"])}</td>{_num(s["played"])}{_num(s["won"])}{_num(s["lost"])}'
            f'{_num(s["points"])}{_num(format(s["nrr"] or 0, "+.3f"))}</tr>'
            for s in standings
        ]
        body += "<h2>Points table</h2>" + _table(["Team", ">P", ">W", ">L", ">Pts", ">NRR"], rows)
    played, upcoming = [], []
    for m in data["matches"]:
        a, b = teams.get(m["team_a_id"], "TBD"), teams.get(m["team_b_id"], "TBD")
        label = esc(f"{a} vs {b}")
        stage = esc(m["stage_name"] or "")
        if m["status"] in PLAYED and m["match_code"]:
            score = " / ".join(
                s for s in (
                    f'{esc(a)} {_score(m.get("team_a_runs"), m.get("team_a_wickets"), m.get("team_a_overs"))}' if m.get("team_a_runs") is not None else "",
                    f'{esc(b)} {_score(m.get("team_b_runs"), m.get("team_b_wickets"), m.get("team_b_overs"))}' if m.get("team_b_runs") is not None else "",
                ) if s
            )
            played.append(
                f'<tr><td><a href="/{match_path(a, b, m["match_code"])}">{label}</a><span class="sub">{stage}</span></td>'
                f'<td>{score}<span class="sub">{esc(m["result_summary"] or "Live")}</span></td></tr>'
            )
        elif m["status"] not in PLAYED:
            when = " ".join(p for p in (m["match_date"], m["time_slot"]) if p)
            upcoming.append(f'<tr><td>{label}<span class="sub">{stage}</span></td><td>{esc(when or "To be scheduled")}</td></tr>')
    if played:
        body += "<h2>Results</h2>" + _table(["Match", "Score"], played)
    if upcoming:
        body += "<h2>Fixtures</h2>" + _table(["Match", "When"], upcoming)
    if teams:
        body += "<h2>Teams</h2><p>" + ", ".join(esc(n) for n in teams.values()) + "</p>"
    if WEB_APP_URL:
        body += (f'<div class="box"><a href="{WEB_APP_URL}/tournament/{tournament_id}"><strong>Open this tournament in the CRIXONE app</strong></a>'
                 "<br/>Live scores, leaderboards and player stats.</div>")
    desc = esc(_clip(f'{t["name"]}: points table, results and fixtures. ' + ", ".join(facts[:4]) + "."), quote=True)
    crumb = '<div class="crumb"><a href="/">Home</a> &rsaquo; <a href="/tournaments">Tournaments</a></div>'
    event = {
        "@context": "https://schema.org", "@type": "SportsEvent", "sport": "Cricket", "name": t["name"],
        "url": f"{PUBLIC_BASE_URL}/{path}", "description": f'{t["name"]}: points table, results and fixtures.',
        "competitor": [{"@type": "SportsTeam", "name": n} for n in teams.values()],
    }
    if t["start_date"]:
        event["startDate"] = t["start_date"]
    if t["end_date"]:
        event["endDate"] = t["end_date"]
    if t["location"]:
        event["location"] = {"@type": "Place", "name": t["location"], "address": t["location"]}
    if t["organizer_name"]:
        event["organizer"] = {"@type": "Organization", "name": t["organizer_name"]}
    head = _ld(event, [("Home", ""), ("Tournaments", "tournaments"), (t["name"], path)])
    return shell(esc(t["name"]), desc, path, body, crumb, head)


async def _id_by_code(schema, column, slug: str) -> int:
    async with db.AsyncSessionLocal() as session:
        found = (await session.execute(select(schema.id).where(column == _code(slug)))).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=404, detail="Page not found")
    return found


@router.get("/matches", response_class=HTMLResponse)
async def matches_index():
    async def build():
        async with db.AsyncSessionLocal() as session:
            rows = await played_matches(session, 200)
        items = [
            f'<tr><td><a href="/{match_path(a, b, code)}">{esc(f"{a} vs {b}")}</a>'
            f'<span class="sub">{date.strftime("%d %B %Y") if date else ""}</span></td>'
            f'<td>{esc(result or ("Live now" if status == "live" else ""))}</td></tr>'
            for code, a, b, result, status, date, _ in rows
        ]
        body = '<p class="lead">Results and full scorecards of recent cricket matches scored ball by ball on CRIXONE.</p>'
        body += _table(["Match", "Result"], items) if items else "<p>No matches have been scored yet.</p>"
        return shell("Cricket match results and scorecards", "Recent local cricket match results with full scorecards, scored ball by ball on CRIXONE.", "matches", body)
    return await _cached_page("page:matches", build)


@router.get("/live", response_class=HTMLResponse)
async def live_index():
    async def build():
        async with db.AsyncSessionLocal() as session:
            rows = _schedule_rows(await scheduled_matches(session, ("live",)), link=True)
        body = '<p class="lead">Local cricket matches being scored ball by ball on CRIXONE right now.</p>'
        body += _table(["Match", "Tournament"], rows) if rows else "<p>No match is live at the moment.</p>"
        return shell("Live cricket scores", "Live scores of local cricket matches being scored ball by ball on CRIXONE right now.", "live", body + _MORE)
    return await _cached_page("page:live", build)


@router.get("/upcoming", response_class=HTMLResponse)
async def upcoming_index():
    async def build():
        async with db.AsyncSessionLocal() as session:
            rows = _schedule_rows(await scheduled_matches(session, ("upcoming", "toss")), link=False)
        body = '<p class="lead">Local cricket matches and tournament fixtures scheduled on CRIXONE.</p>'
        body += _table(["Match", "Tournament"], rows) if rows else "<p>No upcoming matches are scheduled yet.</p>"
        return shell("Upcoming cricket matches", "Upcoming local cricket matches and tournament fixtures scheduled on CRIXONE.", "upcoming", body + _MORE)
    return await _cached_page("page:upcoming", build)


@router.get("/tournaments", response_class=HTMLResponse)
async def tournaments_index():
    async def build():
        async with db.AsyncSessionLocal() as session:
            rows = await listed_tournaments(session, 200)
        items = [
            f'<a href="/{tournament_path(name, code)}"><strong>{esc(name)}</strong>'
            f'{esc(" · ".join(p for p in (location, (status or "").replace("_", " ").title()) if p))}</a>'
            for code, name, location, status, _ in rows
        ]
        body = '<p class="lead">Points tables, results and fixtures of local cricket tournaments run on CRIXONE.</p>'
        body += f'<div class="cards">{"".join(items)}</div>' if items else "<p>No tournaments yet.</p>"
        return shell("Cricket tournaments", "Local cricket tournaments on CRIXONE with points tables, results and fixtures.", "tournaments", body)
    return await _cached_page("page:tournaments", build)


@router.get("/matches/{slug}", response_class=HTMLResponse)
async def match_page(slug: str):
    match_id = await _id_by_code(MatchSchema, MatchSchema.match_code, slug)
    return await _cached_page(f"page:m:{match_id}", lambda: _match_page(match_id))


@router.get("/tournaments/{slug}", response_class=HTMLResponse)
async def tournament_page(slug: str):
    tournament_id = await _id_by_code(TournamentSchema, TournamentSchema.tournament_code, slug)
    return await _cached_page(f"page:t:{tournament_id}", lambda: _tournament_page(tournament_id))
