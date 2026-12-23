from tests.test_regression_core_flows import _cleanup, _ok, _register, _sql, _team_with_players


async def test_named_share_links_open_the_right_match_and_tournament(client):
    user_id, headers = await _register(client)
    try:
        team_a, _ = await _team_with_players(client, headers, "Share A")
        team_b, _ = await _team_with_players(client, headers, "Share B")
        match = await _ok(await client.post("/api/matches", headers=headers, json={
            "team_a_id": team_a, "team_b_id": team_b, "overs": 2,
        }))
        mid = match["id"]
        code = (await _sql("SELECT match_code FROM matches WHERE id = :m", {"m": mid}))[0][0]
        tournament = await _ok(await client.post("/api/tournaments", headers=headers, json={
            "name": "Share Cup", "tournament_type": "league_knockout", "overs_per_match": 2,
        }))
        tid = tournament["id"]
        tcode = (await _sql("SELECT tournament_code FROM tournaments WHERE id = :t", {"t": tid}))[0][0]

        for path, target in (
            (f"/m/share-a-vs-share-b-{code}", f"match/{mid}"),
            (f"/m/{code.lower()}", f"match/{mid}"),
            (f"/m/renamed-teams-{code}/scorecard", f"match/{mid}/scorecard"),
            (f"/t/share-cup-{tcode}", f"tournament/{tid}"),
            (f"/share/match/{mid}", f"match/{mid}"),
            (f"/share/tournament/{tid}", f"tournament/{tid}"),
        ):
            res = await client.get(path)
            assert res.status_code == 200, path
            assert f"{target}\"" in res.text or f"{target}#" in res.text, path

        for path in ("/m/share-a-vs-share-b-ZZZZZZZ", f"/t/{code}", f"/m/{tcode}"):
            assert (await client.get(path)).status_code == 404, path

        scorecard = await _ok(await client.get(f"/api/matches/{mid}/scorecard"))
        assert scorecard["match_code"] == code
    finally:
        await _cleanup(user_id)
