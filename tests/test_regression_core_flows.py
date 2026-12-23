"""Regression: the core match and tournament journeys still work end to end
with the wallet in the path, and points move exactly once per paid action."""
import random

import pytest
from sqlalchemy import text

from src.database.postgres.db import db


@pytest.fixture(autouse=True, params=[True, False], ids=["points_on", "points_off"])
def _points_mode(request, monkeypatch):
    from src.app.api import config
    monkeypatch.setattr(config, "POINTS_ENABLED", request.param)


def _costs(wallet: dict) -> dict:
    return wallet["costs"] if wallet["enabled"] else {k: 0 for k in wallet["costs"]}


def _random_mobile() -> str:
    return "9" + "".join(str(random.randint(0, 9)) for _ in range(9))


async def _sql(query: str, params: dict | None = None):
    async with db.AsyncSessionLocal() as session:
        result = await session.execute(text(query), params or {})
        rows = result.all() if result.returns_rows else None
        await session.commit()
        return rows


async def _cleanup(user_id: int):
    match_ids = [r[0] for r in await _sql("SELECT id FROM matches WHERE created_by = :u", {"u": user_id})]
    for mid in match_ids:
        for stmt in (
            "DELETE FROM fall_of_wickets WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)",
            "DELETE FROM partnerships WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)",
            "DELETE FROM overs WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)",
            "DELETE FROM deliveries WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)",
            "DELETE FROM batting_scorecards WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)",
            "DELETE FROM bowling_scorecards WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)",
            "DELETE FROM match_events WHERE match_id = :m",
            "DELETE FROM match_squads WHERE match_id = :m",
            "DELETE FROM innings WHERE match_id = :m",
            "DELETE FROM matches WHERE id = :m",
        ):
            await _sql(stmt, {"m": mid})
    for stmt in (
        "DELETE FROM tournament_group_teams WHERE group_id IN (SELECT g.id FROM tournament_groups g "
        "JOIN tournament_stages s ON s.id = g.stage_id JOIN tournaments t ON t.id = s.tournament_id WHERE t.created_by = :u)",
        "DELETE FROM tournament_groups WHERE stage_id IN (SELECT s.id FROM tournament_stages s "
        "JOIN tournaments t ON t.id = s.tournament_id WHERE t.created_by = :u)",
        "DELETE FROM tournament_stages WHERE tournament_id IN (SELECT id FROM tournaments WHERE created_by = :u)",
        "DELETE FROM tournament_teams WHERE tournament_id IN (SELECT id FROM tournaments WHERE created_by = :u)",
        "DELETE FROM tournaments WHERE created_by = :u",
        "DELETE FROM team_players WHERE team_id IN (SELECT id FROM teams WHERE created_by = :u)",
        "DELETE FROM teams WHERE created_by = :u",
        "DELETE FROM players WHERE created_by = :u OR user_id = :u",
        "DELETE FROM users WHERE id = :u",
    ):
        await _sql(stmt, {"u": user_id})


async def _register(client):
    r = await client.post("/api/auth/register", json={
        "first_name": "Regress", "last_name": "Flow", "mobile": _random_mobile(),
        "email": None, "password": "TestPass123!",
    })
    assert r.status_code in (200, 201), r.text
    body = r.json()
    return body["user"]["id"], {"Authorization": f"Bearer {body['access_token']}"}


async def _ok(response, *codes):
    assert response.status_code in (codes or (200, 201)), f"{response.request.method} {response.request.url.path} -> {response.status_code} {response.text}"
    return response.json()


async def _team_with_players(client, headers, name: str, size: int = 3):
    team = await _ok(await client.post("/api/teams", headers=headers, json={"name": f"{name} {random.randint(1000, 9999)}"}))
    player_ids = []
    for i in range(size):
        player = await _ok(await client.post("/api/players", headers=headers, json={
            "first_name": f"{name[:6]}P{i}", "is_guest": True,
        }))
        await _ok(await client.post(f"/api/teams/{team['id']}/players", headers=headers, json={"player_id": player["id"]}))
        player_ids.append(player["id"])
    return team["id"], player_ids


async def _wallet(client, headers):
    return await _ok(await client.get("/api/points", headers=headers))


async def _ledger(user_id: int):
    return await _sql(
        "SELECT reason, delta, ref_id FROM point_transactions WHERE user_id = :u ORDER BY id", {"u": user_id},
    )


async def _play_innings(client, headers, match_id, batting_team, striker, non_striker, bowler, balls):
    await _ok(await client.post(f"/api/matches/{match_id}/start-innings", headers=headers, json={
        "batting_team_id": batting_team, "striker_id": striker, "non_striker_id": non_striker, "bowler_id": bowler,
    }))
    last = None
    for ball in balls:
        last = await _ok(await client.post(f"/api/matches/{match_id}/score", headers=headers, json=ball))
    return last


async def test_quick_match_full_lifecycle_charges_once(client):
    user_id, headers = await _register(client)
    try:
        team_a, players_a = await _team_with_players(client, headers, "Alpha")
        team_b, players_b = await _team_with_players(client, headers, "Bravo")
        wallet = await _wallet(client, headers)
        start, cost = wallet["balance"], _costs(wallet)["match"]

        match = await _ok(await client.post("/api/matches", headers=headers, json={
            "team_a_id": team_a, "team_b_id": team_b, "overs": 1, "name": "Regression Friendly",
        }))
        match_id = match["id"]
        assert match["status"] == "upcoming"

        await _ok(await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                    json={"toss_winner_id": team_a, "toss_decision": "bat"}))
        await _ok(await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                    json={"toss_winner_id": team_b, "toss_decision": "bowl"}))
        for team_id, players in ((team_a, players_a), (team_b, players_b)):
            await _ok(await client.post(f"/api/matches/{match_id}/squads", headers=headers, json={
                "team_id": team_id,
                "players": [{"player_id": p, "batting_order": i + 1} for i, p in enumerate(players)],
            }))

        first = [
            {"batsman_runs": 1}, {"batsman_runs": 4, "is_boundary": True}, {"extra_type": "wide", "extra_runs": 1},
            {"batsman_runs": 0}, {"batsman_runs": 2}, {"batsman_runs": 6, "is_six": True}, {"batsman_runs": 1},
        ]
        await _play_innings(client, headers, match_id, team_a, players_a[0], players_a[1], players_b[0], first)
        detail = await _ok(await client.get(f"/api/matches/{match_id}", headers=headers))
        if detail.get("status") != "completed" and (detail.get("current_innings") or 1) == 1:
            ended = await client.post(f"/api/matches/{match_id}/end-innings", headers=headers)
            assert ended.status_code in (200, 400), ended.text

        chase = [{"batsman_runs": 6, "is_six": True}] * 3
        last = await _play_innings(client, headers, match_id, team_b, players_b[0], players_b[1], players_a[0], chase)
        assert last["innings_complete"] is True, last
        # The scorer confirms the result; the app does not auto-finalise a match.
        await _ok(await client.post(f"/api/matches/{match_id}/end-match", headers=headers))

        detail = await _ok(await client.get(f"/api/matches/{match_id}", headers=headers))
        assert detail["status"] == "completed", detail
        assert detail.get("winner_id") == team_b, detail
        scorecard = await client.get(f"/api/matches/{match_id}/scorecard", headers=headers)
        assert scorecard.status_code == 200, scorecard.text

        assert (await _wallet(client, headers))["balance"] == start - cost
        charged = [("match_create", -cost, match_id)] if cost else []
        assert await _ledger(user_id) == [("signup_bonus", start, None)] + charged
    finally:
        await _cleanup(user_id)


async def test_invalid_toss_and_non_owner_toss_never_charge(client):
    owner_id, owner = await _register(client)
    other_id, other = await _register(client)
    try:
        team_a, _ = await _team_with_players(client, owner, "Gamma", 1)
        team_b, _ = await _team_with_players(client, owner, "Delta", 1)
        tournament = await _ok(await client.post("/api/tournaments", headers=owner, json={"name": "Guard Cup"}))
        match = await _ok(await client.post("/api/matches", headers=owner, json={
            "tournament_id": tournament["id"], "team_a_id": team_a, "team_b_id": team_b, "overs": 2,
        }))
        owner_before = (await _wallet(client, owner))["balance"]
        other_before = (await _wallet(client, other))["balance"]

        bad_team = await client.post(f"/api/matches/{match['id']}/toss", headers=owner,
                                     json={"toss_winner_id": 987654321, "toss_decision": "bat"})
        assert bad_team.status_code == 400, bad_team.text
        intruder = await client.post(f"/api/matches/{match['id']}/toss", headers=other,
                                     json={"toss_winner_id": team_a, "toss_decision": "bat"})
        assert intruder.status_code == 403, intruder.text
        missing = await client.post("/api/matches/987654321/toss", headers=owner,
                                    json={"toss_winner_id": team_a, "toss_decision": "bat"})
        assert missing.status_code == 404, missing.text

        assert (await _wallet(client, owner))["balance"] == owner_before
        assert (await _wallet(client, other))["balance"] == other_before
        foreign = await client.post("/api/matches", headers=other, json={
            "tournament_id": tournament["id"], "team_a_id": team_a, "team_b_id": team_b, "overs": 2,
        })
        assert foreign.status_code == 403, foreign.text
        assert (await _wallet(client, other))["balance"] == other_before
    finally:
        await _cleanup(owner_id)
        await _cleanup(other_id)


async def test_tournament_stage_flow_charges_per_started_match_and_refunds_on_reset(client):
    user_id, headers = await _register(client)
    try:
        teams = [(await _team_with_players(client, headers, name, 2))[0] for name in ("North", "South", "East", "West")]
        wallet = await _wallet(client, headers)
        start, costs = wallet["balance"], _costs(wallet)

        tournament = await _ok(await client.post("/api/tournaments", headers=headers, json={
            "name": "Regression League", "tournament_type": "league_knockout", "overs_per_match": 2,
        }))
        tid = tournament["id"]
        for team_id in teams:
            await _ok(await client.post(f"/api/tournaments/{tid}/teams", headers=headers, json={"team_id": team_id}))
        stages = await _ok(await client.post(f"/api/tournaments/{tid}/stages", headers=headers,
                                             json={"stages": [{"name": "group"}]}))
        stage_id = stages["stages"][0]["id"]
        await _ok(await client.post(f"/api/tournaments/{tid}/stages/{stage_id}/groups", headers=headers,
                                    json={"groups": [{"name": "Group A", "team_ids": teams}]}))
        generated = await _ok(await client.post(f"/api/tournaments/{tid}/stages/{stage_id}/generate-matches", headers=headers))
        assert generated["matches_created"] == 6
        after_setup = start - costs["tournament"]
        assert (await _wallet(client, headers))["balance"] == after_setup

        rows = await _sql(
            "SELECT id, team_a_id FROM matches WHERE tournament_id = :t ORDER BY id LIMIT 2", {"t": tid},
        )
        for match_id, team_a in rows:
            await _ok(await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                        json={"toss_winner_id": team_a, "toss_decision": "bat"}))
        assert (await _wallet(client, headers))["balance"] == after_setup - 2 * costs["scheduled_match"]

        detail = await _ok(await client.get(f"/api/tournaments/{tid}", headers=headers))
        assert len(detail["matches"]) == 6 and len(detail["teams"]) == 4

        await _ok(await client.post(f"/api/tournaments/{tid}/stages/{stage_id}/reset", headers=headers))
        assert (await _wallet(client, headers))["balance"] == after_setup
        remaining = await _sql("SELECT COUNT(*) FROM matches WHERE tournament_id = :t", {"t": tid})
        assert remaining[0][0] == 0

        regenerated = await _ok(await client.post(f"/api/tournaments/{tid}/stages/{stage_id}/generate-matches", headers=headers))
        assert regenerated["matches_created"] == 6
        match_id, team_a = (await _sql(
            "SELECT id, team_a_id FROM matches WHERE tournament_id = :t ORDER BY id LIMIT 1", {"t": tid},
        ))[0]
        await _ok(await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                    json={"toss_winner_id": team_a, "toss_decision": "bowl"}))
        await _ok(await client.delete(f"/api/tournaments/{tid}/stages/{stage_id}", headers=headers))
        assert (await _wallet(client, headers))["balance"] == after_setup

        consistent = await _sql(
            "SELECT u.points = COALESCE((SELECT SUM(delta) FROM point_transactions WHERE user_id = u.id), 0) "
            "FROM users u WHERE u.id = :u", {"u": user_id},
        )
        assert consistent[0][0] is True
        reasons = [r[0] for r in await _ledger(user_id)]
        expected = 3 if wallet["enabled"] else 0
        assert reasons.count("scheduled_match_start") == expected and reasons.count("refund") == expected
    finally:
        await _cleanup(user_id)


async def test_started_match_is_not_refunded_when_deleted(client):
    user_id, headers = await _register(client)
    try:
        team_a, players_a = await _team_with_players(client, headers, "Home", 2)
        team_b, players_b = await _team_with_players(client, headers, "Away", 2)
        tournament = await _ok(await client.post("/api/tournaments", headers=headers, json={"name": "Live Cup"}))
        match = await _ok(await client.post("/api/matches", headers=headers, json={
            "tournament_id": tournament["id"], "team_a_id": team_a, "team_b_id": team_b, "overs": 1,
        }))
        match_id = match["id"]
        await _ok(await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                    json={"toss_winner_id": team_a, "toss_decision": "bat"}))
        for team_id, players in ((team_a, players_a), (team_b, players_b)):
            await _ok(await client.post(f"/api/matches/{match_id}/squads", headers=headers, json={
                "team_id": team_id, "players": [{"player_id": p} for p in players],
            }))
        await _play_innings(client, headers, match_id, team_a, players_a[0], players_a[1], players_b[0],
                            [{"batsman_runs": 1}])
        live_balance = (await _wallet(client, headers))["balance"]

        retoss = await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                   json={"toss_winner_id": team_b, "toss_decision": "bat"})
        assert retoss.status_code == 400, retoss.text
        await _ok(await client.delete(f"/api/tournaments/{tournament['id']}/matches/{match_id}", headers=headers))
        assert (await _wallet(client, headers))["balance"] == live_balance
        assert "refund" not in [r[0] for r in await _ledger(user_id)]
    finally:
        await _cleanup(user_id)


async def test_all_out_side_is_charged_full_overs_in_net_run_rate(client):
    user_id, headers = await _register(client)
    try:
        team_a, players_a = await _team_with_players(client, headers, "Short")
        team_b, players_b = await _team_with_players(client, headers, "Chase")
        tournament = await _ok(await client.post("/api/tournaments", headers=headers, json={
            "name": "NRR Regression", "tournament_type": "league_knockout", "overs_per_match": 2,
        }))
        tid = tournament["id"]
        for team_id in (team_a, team_b):
            await _ok(await client.post(f"/api/tournaments/{tid}/teams", headers=headers, json={"team_id": team_id}))
        stages = await _ok(await client.post(f"/api/tournaments/{tid}/stages", headers=headers,
                                             json={"stages": [{"name": "group"}]}))
        stage_id = stages["stages"][0]["id"]
        await _ok(await client.post(f"/api/tournaments/{tid}/stages/{stage_id}/groups", headers=headers,
                                    json={"groups": [{"name": "Group A", "team_ids": [team_a, team_b]}]}))
        await _ok(await client.post(f"/api/tournaments/{tid}/stages/{stage_id}/generate-matches", headers=headers))
        match_id = (await _sql("SELECT id FROM matches WHERE tournament_id = :t", {"t": tid}))[0][0]

        await _ok(await client.post(f"/api/matches/{match_id}/toss", headers=headers,
                                    json={"toss_winner_id": team_a, "toss_decision": "bat"}))
        for team_id, players in ((team_a, players_a), (team_b, players_b)):
            await _ok(await client.post(f"/api/matches/{match_id}/squads", headers=headers, json={
                "team_id": team_id,
                "players": [{"player_id": p, "batting_order": i + 1} for i, p in enumerate(players)],
            }))

        collapse = [
            {"batsman_runs": 4, "is_boundary": True},
            {"is_wicket": True, "wicket_type": "bowled", "dismissed_player_id": players_a[0], "new_batsman_id": players_a[2]},
            {"is_wicket": True, "wicket_type": "bowled", "dismissed_player_id": players_a[2]},
        ]
        last = await _play_innings(client, headers, match_id, team_a, players_a[0], players_a[1], players_b[0], collapse)
        assert last["innings_complete"] is True, last
        detail = await _ok(await client.get(f"/api/matches/{match_id}", headers=headers))
        if (detail.get("current_innings") or 1) == 1:
            ended = await client.post(f"/api/matches/{match_id}/end-innings", headers=headers)
            assert ended.status_code in (200, 400), ended.text

        last = await _play_innings(client, headers, match_id, team_b, players_b[0], players_b[1], players_a[0],
                                   [{"batsman_runs": 6, "is_six": True}])
        assert last["innings_complete"] is True, last
        await _ok(await client.post(f"/api/matches/{match_id}/end-match", headers=headers))

        innings = await _sql(
            "SELECT batting_team_id, total_runs, total_overs FROM innings WHERE match_id = :m ORDER BY innings_number",
            {"m": match_id},
        )
        assert [tuple(r) for r in innings] == [(team_a, 4, 0.3), (team_b, 6, 0.1)]

        # A: 4 runs charged over the full 2 overs = 2.0. B: 6 runs off the 1 ball it needed = 36.0.
        expected = {team_a: -34.0, team_b: 34.0}
        table = (await _ok(await client.get(f"/api/tournaments/{tid}/standings", headers=headers)))["standings"]
        assert {row["team_id"]: row["nrr"] for row in table} == expected
        stage = await _ok(await client.get(f"/api/tournaments/{tid}/stages/{stage_id}/standings", headers=headers))
        groups = stage if isinstance(stage, list) else stage.get("groups") or stage.get("standings")
        assert {row["team_id"]: row["nrr"] for row in groups[0]["standings"]} == expected
    finally:
        await _cleanup(user_id)


async def test_commentary_shows_each_ball_straight_after_it_is_scored(client):
    user_id, headers = await _register(client)
    try:
        team_a, players_a = await _team_with_players(client, headers, "Comm A")
        team_b, players_b = await _team_with_players(client, headers, "Comm B")
        match = await _ok(await client.post("/api/matches", headers=headers, json={
            "team_a_id": team_a, "team_b_id": team_b, "overs": 2,
        }))
        mid = match["id"]
        await _ok(await client.post(f"/api/matches/{mid}/toss", headers=headers,
                                    json={"toss_winner_id": team_a, "toss_decision": "bat"}))
        for team_id, players in ((team_a, players_a), (team_b, players_b)):
            await _ok(await client.post(f"/api/matches/{mid}/squads", headers=headers, json={
                "team_id": team_id, "players": [{"player_id": p, "batting_order": i + 1} for i, p in enumerate(players)],
            }))
        await _ok(await client.post(f"/api/matches/{mid}/start-innings", headers=headers, json={
            "batting_team_id": team_a, "striker_id": players_a[0], "non_striker_id": players_a[1], "bowler_id": players_b[0],
        }))

        async def commentary():
            return await _ok(await client.get(f"/api/matches/{mid}/commentary", params={"innings_number": 1, "limit": 20, "offset": 0}))

        for ball in range(1, 4):
            await _ok(await client.post(f"/api/matches/{mid}/score", headers=headers, json={"batsman_runs": ball}))
            assert len(await commentary()) == ball
        await _ok(await client.post(f"/api/matches/{mid}/undo", headers=headers))
        assert len(await commentary()) == 2
    finally:
        await _cleanup(user_id)
