import json
import re

from tests.test_regression_core_flows import _cleanup, _ok, _register, _sql, _team_with_players


async def test_public_match_and_tournament_pages_carry_the_real_scores(client, monkeypatch):
    user_id, headers = await _register(client)
    try:
        team_a, players_a = await _team_with_players(client, headers, "Seo <b>Lions")
        team_b, players_b = await _team_with_players(client, headers, "Seo Tigers")
        tournament = await _ok(await client.post("/api/tournaments", headers=headers, json={
            "name": "Seo Cup", "tournament_type": "league_knockout", "overs_per_match": 2,
            "ball_type": "<script src=//x.y>", "location": "A & B <i>Ground",
        }))
        tid = tournament["id"]
        tcode = (await _sql("SELECT tournament_code FROM tournaments WHERE id = :t", {"t": tid}))[0][0]
        match = await _ok(await client.post("/api/matches", headers=headers, json={
            "team_a_id": team_a, "team_b_id": team_b, "overs": 2,
        }))
        mid = match["id"]
        code = (await _sql("SELECT match_code FROM matches WHERE id = :m", {"m": mid}))[0][0]

        from src.database.redis.match_cache import MatchCache
        for key in ("page:upcoming", "page:live"):
            await MatchCache.set_generic(key, None)
        listed = await client.get("/upcoming")
        assert listed.status_code == 200 and "Seo Tigers" in listed.text and "<b>Lions" not in listed.text

        upcoming = await client.get(f"/matches/{code}")
        assert upcoming.status_code == 200
        assert 'name="robots" content="noindex"' in upcoming.text
        assert code not in (await client.get("/sitemap.xml")).text

        await _ok(await client.post(f"/api/matches/{mid}/toss", headers=headers,
                                    json={"toss_winner_id": team_a, "toss_decision": "bat"}))
        for team_id, players in ((team_a, players_a), (team_b, players_b)):
            await _ok(await client.post(f"/api/matches/{mid}/squads", headers=headers, json={
                "team_id": team_id, "players": [{"player_id": p, "batting_order": i + 1} for i, p in enumerate(players)],
            }))
        await _ok(await client.post(f"/api/matches/{mid}/start-innings", headers=headers, json={
            "batting_team_id": team_a, "striker_id": players_a[0], "non_striker_id": players_a[1], "bowler_id": players_b[0],
        }))
        for runs in (4, 6, 1):
            await _ok(await client.post(f"/api/matches/{mid}/score", headers=headers, json={"batsman_runs": runs}))

        from src.app.api import public_pages
        from src.database.redis.match_cache import MatchCache

        async def fresh():
            for key in (f"page:m:{mid}", "page:sitemap", "page:matches"):
                await MatchCache.set_generic(key, None)

        await MatchCache.set_generic("page:live", None)
        live = await client.get("/live")
        assert live.status_code == 200 and f"-{code}\"" in live.text
        home = (await client.get("/")).text
        assert all(f'href="/{p}"' in home for p in ("live", "upcoming", "matches", "tournaments"))
        assert '"@type": "WebSite"' in home and '"@type": "Organization"' in home

        await fresh()
        short = await client.get(f"/matches/{code}")
        assert "11/0" in short.text and 'name="robots" content="noindex"' in short.text
        assert code not in (await client.get("/sitemap.xml")).text
        assert code not in (await client.get("/matches")).text

        monkeypatch.setattr(public_pages, "MIN_OVERS", 0)
        await fresh()

        page = await client.get(f"/matches/anything-{code.lower()}")
        assert page.status_code == 200
        text = page.text
        assert "noindex" not in text
        assert "11/0" in text
        assert "Seo &lt;b&gt;Lions" in text and "<b>Lions" not in text
        slug = re.search(rf'rel="canonical" href="[^"]*/matches/(seo-b-lions-\d+-vs-seo-tigers-\d+-{code})"', text).group(1)
        assert "http-equiv=\"refresh\"" not in text and "location.replace" not in text
        blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', text)]
        assert {b["@type"] for b in blocks} == {"SportsEvent", "BreadcrumbList"}
        wanted = ("description", "eventStatus", "image", "performer", "organizer")
        assert all(blocks[0].get(k) for k in wanted) and "url" in blocks[0]["organizer"]

        sitemap = (await client.get("/sitemap.xml")).text
        assert f"/matches/{slug}</loc><lastmod>" in sitemap
        assert f'href="/matches/{slug}"' in (await client.get("/matches")).text

        cup = await client.get(f"/tournaments/seo-cup-{tcode}")
        assert cup.status_code == 200 and "Seo Cup" in cup.text
        assert f"/tournaments/seo-cup-{tcode}\"" in cup.text
        assert "<script src=//x.y>" not in cup.text.lower() and "<i>Ground" not in cup.text
        assert "A &amp; B &lt;i&gt;Ground" in cup.text and "&amp;amp;" not in cup.text
        assert "Seo Cup" in (await client.get("/tournaments")).text
        event = json.loads(re.findall(r'<script type="application/ld\+json">(.*?)</script>', cup.text)[0])
        missing = [k for k in wanted if not event.get(k) and (k != "performer" or event["competitor"])]
        assert not missing and "url" in event["organizer"], missing

        for path in ("/matches/nope-ZZZZZZZ", f"/tournaments/{code}", f"/matches/{tcode}"):
            assert (await client.get(path)).status_code == 404, path

        share = await client.get(f"/m/{code}")
        assert 'og:image" content=""' not in share.text and "/logo.png" in share.text
    finally:
        await _cleanup(user_id)
