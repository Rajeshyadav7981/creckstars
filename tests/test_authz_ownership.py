"""Regression: a logged-in user who does not own a match, tournament, team or
player cannot change it, and a guest cannot change anything."""
import pytest

from tests.test_regression_core_flows import _cleanup, _ok, _register, _sql, _team_with_players


async def _victim_world(client, headers):
    team_a, players_a = await _team_with_players(client, headers, "Victim")
    team_b, players_b = await _team_with_players(client, headers, "Rival")
    match = await _ok(await client.post("/api/matches", headers=headers, json={
        "team_a_id": team_a, "team_b_id": team_b, "overs": 2, "name": "Owned Match",
    }))
    mid = match["id"]
    await _ok(await client.post(f"/api/matches/{mid}/toss", headers=headers,
                                json={"toss_winner_id": team_a, "toss_decision": "bat"}))
    squads = {}
    for team_id, players in ((team_a, players_a), (team_b, players_b)):
        squads[team_id] = {"team_id": team_id, "players": [{"player_id": p, "batting_order": i + 1} for i, p in enumerate(players)]}
        await _ok(await client.post(f"/api/matches/{mid}/squads", headers=headers, json=squads[team_id]))
    innings = {"batting_team_id": team_a, "striker_id": players_a[0], "non_striker_id": players_a[1], "bowler_id": players_b[0]}
    await _ok(await client.post(f"/api/matches/{mid}/start-innings", headers=headers, json=innings))
    await _ok(await client.post(f"/api/matches/{mid}/score", headers=headers, json={"batsman_runs": 1}))

    tournament = await _ok(await client.post("/api/tournaments", headers=headers, json={
        "name": "Owned Cup", "tournament_type": "league_knockout", "overs_per_match": 2,
    }))
    tid = tournament["id"]
    for team_id in (team_a, team_b):
        await _ok(await client.post(f"/api/tournaments/{tid}/teams", headers=headers, json={"team_id": team_id}))
    stages = await _ok(await client.post(f"/api/tournaments/{tid}/stages", headers=headers, json={"stages": [{"name": "group"}]}))
    sid = stages["stages"][0]["id"]
    groups = {"groups": [{"name": "Group A", "team_ids": [team_a, team_b]}]}
    await _ok(await client.post(f"/api/tournaments/{tid}/stages/{sid}/groups", headers=headers, json=groups))
    await _ok(await client.post(f"/api/tournaments/{tid}/stages/{sid}/generate-matches", headers=headers))
    tmid = (await _sql("SELECT id FROM matches WHERE tournament_id = :t", {"t": tid}))[0][0]

    m, t, s = f"/api/matches/{mid}", f"/api/tournaments/{tid}", f"/api/tournaments/{tid}/stages/{sid}"
    attacks = [
        ("POST", "/api/matches", {"team_a_id": team_a, "team_b_id": team_b, "overs": 2, "tournament_id": tid}),
        ("PATCH", m, {"name": "hacked"}),
        ("POST", f"{m}/toss", {"toss_winner_id": team_b, "toss_decision": "bowl"}),
        ("POST", f"{m}/squads", squads[team_a]),
        ("POST", f"{m}/start-innings", innings),
        ("POST", f"{m}/score", {"batsman_runs": 6, "is_six": True}),
        ("POST", f"{m}/undo", None),
        ("POST", f"{m}/end-over", {"next_bowler_id": players_b[1]}),
        ("POST", f"{m}/end-innings", None),
        ("POST", f"{m}/declare-innings", None),
        ("POST", f"{m}/end-match", None),
        ("POST", f"{m}/swap-batters", None),
        ("POST", f"{m}/retired-hurt", {"player_id": players_a[0], "new_batsman_id": players_a[2]}),
        ("POST", f"{m}/revert", {}),
        ("POST", f"{m}/broadcast", {"message": "hacked"}),
        ("DELETE", f"{m}/broadcast", None),
        ("POST", f"{m}/abandon", {"reason": "hacked"}),
        ("POST", f"{m}/no-result", {"reason": "hacked"}),
        ("PUT", t, {"name": "hacked"}),
        ("POST", f"{t}/teams", {"team_id": team_a}),
        ("DELETE", f"{t}/teams/{team_a}", None),
        ("POST", f"{t}/stages", {"stages": [{"name": "final"}]}),
        ("POST", f"{s}/groups", groups),
        ("POST", f"{s}/swap-bracket", {"match_a_id": tmid, "match_b_id": tmid}),
        ("POST", f"{s}/generate-matches", None),
        ("POST", f"{s}/schedule-matches", {"schedule": [{"match_id": tmid, "time_slot": "hacked"}]}),
        ("PUT", f"{s}/qualification", {"top_n": 1}),
        ("DELETE", s, None),
        ("POST", f"{t}/matches/{tmid}/override", {"winner_id": team_b, "reason": "hacked"}),
        ("DELETE", f"{t}/matches/{tmid}", None),
        ("POST", f"{s}/reset", None),
        ("PATCH", f"/api/teams/{team_a}", {"name": "hacked"}),
        ("POST", f"/api/teams/{team_a}/players", {"player_id": players_b[0]}),
        ("PUT", f"/api/teams/{team_a}/players/{players_a[0]}", {"is_captain": True}),
        ("DELETE", f"/api/teams/{team_a}/players/{players_a[0]}", None),
        ("PUT", f"/api/players/{players_a[0]}", {"first_name": "hacked"}),
    ]
    snapshot_sql = (
        "SELECT (SELECT name FROM matches WHERE id = :m), (SELECT status FROM matches WHERE id = :m), "
        "(SELECT COUNT(*) FROM deliveries d JOIN innings i ON i.id = d.innings_id WHERE i.match_id = :m), "
        "(SELECT name FROM tournaments WHERE id = :t), (SELECT COUNT(*) FROM matches WHERE tournament_id = :t), "
        "(SELECT COUNT(*) FROM tournament_stages WHERE tournament_id = :t), "
        "(SELECT name FROM teams WHERE id = :a), (SELECT COUNT(*) FROM team_players WHERE team_id = :a), "
        "(SELECT first_name FROM players WHERE id = :p), "
        "(SELECT COALESCE(time_slot, '') FROM matches WHERE tournament_id = :t LIMIT 1), "
        "(SELECT COUNT(*) FROM tournament_groups g JOIN tournament_stages st ON st.id = g.stage_id WHERE st.tournament_id = :t)"
    )
    params = {"m": mid, "t": tid, "a": team_a, "p": players_a[0]}
    def crossed(own_tid):
        o = f"/api/tournaments/{own_tid}"
        os_ = f"{o}/stages/{sid}"
        return [
            ("POST", f"{os_}/groups", groups),
            ("POST", f"{os_}/swap-bracket", {"match_a_id": tmid, "match_b_id": tmid}),
            ("POST", f"{os_}/generate-matches", None),
            ("POST", f"{os_}/schedule-matches", {"schedule": [{"match_id": tmid, "time_slot": "hacked"}]}),
            ("PUT", f"{os_}/qualification", {"top_n": 1}),
            ("DELETE", os_, None),
            ("POST", f"{os_}/reset", None),
            ("POST", f"{o}/matches/{tmid}/override", {"winner_id": team_b, "reason": "hacked"}),
            ("DELETE", f"{o}/matches/{tmid}", None),
        ]

    return attacks, snapshot_sql, params, crossed


async def _send(client, method, path, body, headers):
    return await client.request(method, path, headers=headers, **({"json": body} if body is not None else {}))


async def test_other_users_and_guests_cannot_change_owned_data(client):
    owner_id, owner = await _register(client)
    attacker_id, attacker = await _register(client)
    try:
        attacks, snapshot_sql, params, crossed = await _victim_world(client, owner)
        before = [tuple(r) for r in await _sql(snapshot_sql, params)]

        leaks = []
        for method, path, body in attacks:
            as_guest = await _send(client, method, path, body, {})
            if as_guest.status_code != 401:
                leaks.append(("guest", method, path, as_guest.status_code))
            as_other = await _send(client, method, path, body, attacker)
            if as_other.status_code not in (403, 404):
                leaks.append(("other user", method, path, as_other.status_code, as_other.text[:120]))

        own = await _ok(await client.post("/api/tournaments", headers=attacker, json={
            "name": "Attacker Cup", "tournament_type": "league_knockout", "overs_per_match": 2,
        }))
        for method, path, body in crossed(own["id"]):
            res = await _send(client, method, path, body, attacker)
            if res.status_code not in (400, 403, 404):
                leaks.append(("own tournament id, victim stage/match", method, path, res.status_code, res.text[:120]))

        assert not leaks, "\n".join(map(str, leaks))
        assert [tuple(r) for r in await _sql(snapshot_sql, params)] == before
    finally:
        await _cleanup(attacker_id)
        await _cleanup(owner_id)
