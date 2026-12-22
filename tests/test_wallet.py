"""Wallet end-to-end: charges, refunds, purchases, plans, rewarded ads, admin."""
import asyncio
import base64
import hashlib
import hmac
import json
import random
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from src.database.postgres.db import db


def _random_mobile() -> str:
    return "9" + "".join(str(random.randint(0, 9)) for _ in range(9))


async def _sql(query: str, params: dict | None = None):
    async with db.AsyncSessionLocal() as session:
        result = await session.execute(text(query), params or {})
        rows = result.all() if result.returns_rows else None
        await session.commit()
        return rows


async def _cleanup_user(user_id: int):
    for stmt in (
        "DELETE FROM matches WHERE created_by = :u",
        "DELETE FROM tournaments WHERE created_by = :u",
        "DELETE FROM teams WHERE created_by = :u",
        "DELETE FROM user_subscriptions WHERE user_id = :u",
        "DELETE FROM players WHERE user_id = :u",
        "DELETE FROM users WHERE id = :u",
    ):
        await _sql(stmt, {"u": user_id})


@asynccontextmanager
async def _new_user(client):
    r = await client.post("/api/auth/register", json={
        "first_name": "Wallet", "last_name": "Test", "mobile": _random_mobile(),
        "email": None, "password": "TestPass123!",
    })
    assert r.status_code in (200, 201), r.text
    body = r.json()
    user_id = body["user"]["id"]
    try:
        yield user_id, {"Authorization": f"Bearer {body['access_token']}"}
    finally:
        await _cleanup_user(user_id)


@asynccontextmanager
async def _settings(client, admin_headers, **values):
    """Temporarily override wallet settings, restoring the previous values after."""
    current = await client.get("/api/admin/wallet/settings", headers=admin_headers)
    previous = {s["key"]: s["value"] for s in current.json() if s["key"] in values}
    r = await client.put("/api/admin/wallet/settings", headers=admin_headers, json=values)
    assert r.status_code == 200, r.text
    try:
        yield
    finally:
        await client.put("/api/admin/wallet/settings", headers=admin_headers, json=previous)


@pytest.fixture
def make_admin():
    from src.app.api.config import ADMIN_USER_IDS
    added = []

    def _make(user_id: int):
        if user_id not in ADMIN_USER_IDS:
            ADMIN_USER_IDS.add(user_id)
            added.append(user_id)
    yield _make
    for user_id in added:
        ADMIN_USER_IDS.discard(user_id)


async def _balance(client, headers) -> int:
    r = await client.get("/api/points", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["balance"]


async def _teams(client, headers):
    ids = []
    for name in ("Wallet A", "Wallet B"):
        r = await client.post("/api/teams", headers=headers, json={"name": f"{name} {random.randint(1000, 9999)}"})
        assert r.status_code in (200, 201), r.text
        ids.append(r.json()["id"])
    return ids


async def _ledger_is_consistent(user_id: int) -> bool:
    rows = await _sql(
        "SELECT u.points, COALESCE((SELECT SUM(delta) FROM point_transactions WHERE user_id = u.id), 0) "
        "FROM users u WHERE u.id = :u", {"u": user_id},
    )
    return rows[0][0] == rows[0][1]


@pytest.fixture(autouse=True)
def _points_on(monkeypatch):
    from src.app.api import config
    monkeypatch.setattr(config, "POINTS_ENABLED", True)


async def test_points_disabled_makes_everything_free(client, monkeypatch):
    from src.app.api import config
    monkeypatch.setattr(config, "POINTS_ENABLED", False)
    async with _new_user(client) as (user_id, headers):
        summary = (await client.get("/api/points", headers=headers)).json()
        assert summary["enabled"] is False
        before = summary["balance"]
        await _sql("UPDATE users SET points = 0 WHERE id = :u", {"u": user_id})
        a, b = await _teams(client, headers)
        r = await client.post("/api/matches", headers=headers, json={"team_a_id": a, "team_b_id": b, "overs": 6})
        assert r.status_code == 200, r.text
        r = await client.post("/api/tournaments", headers=headers, json={"name": "Free Cup"})
        assert r.status_code == 200, r.text
        rows = await _sql(
            "SELECT count(*) FROM point_transactions WHERE user_id = :u AND delta < 0", {"u": user_id},
        )
        assert rows == [(0,)]
        assert (await client.post("/api/points/ads/sessions", headers=headers)).status_code == 404
        r = await client.post("/api/payments/orders", headers=headers, json={"kind": "pack", "item_id": 1})
        assert r.status_code == 404
        await _sql("UPDATE users SET points = :p WHERE id = :u", {"p": before, "u": user_id})


async def test_overview_returns_everything_for_the_wallet_screen(client):
    async with _new_user(client) as (user_id, headers):
        r = await client.get("/api/points/overview", headers=headers)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["balance"] == data["signup_bonus"]
        assert {"match", "tournament", "scheduled_match"} <= set(data["costs"])
        assert data["packs"] and data["plans"]
        assert data["subscription"] is None
        assert data["payments"]["provider"] == "demo"
        assert data["ads"]["enabled"] is True
        assert data["transactions"][0]["reason"] == "signup_bonus"
        assert await _ledger_is_consistent(user_id)


async def test_match_charge_is_ledgered_against_the_match(client):
    async with _new_user(client) as (user_id, headers):
        a, b = await _teams(client, headers)
        before = await _balance(client, headers)
        r = await client.post("/api/matches", headers=headers, json={"team_a_id": a, "team_b_id": b, "overs": 6})
        assert r.status_code == 200, r.text
        match_id = r.json()["id"]
        cost = (await client.get("/api/points", headers=headers)).json()["costs"]["match"]
        assert await _balance(client, headers) == before - cost
        rows = await _sql(
            "SELECT delta, ref_id FROM point_transactions WHERE user_id = :u AND reason = 'match_create'",
            {"u": user_id},
        )
        assert rows == [(-cost, match_id)]
        assert await _ledger_is_consistent(user_id)


async def test_insufficient_points_blocks_creation_and_creates_nothing(client):
    async with _new_user(client) as (user_id, headers):
        a, b = await _teams(client, headers)
        await _sql("UPDATE users SET points = 3 WHERE id = :u", {"u": user_id})
        r = await client.post("/api/matches", headers=headers, json={"team_a_id": a, "team_b_id": b, "overs": 6})
        assert r.status_code == 402, r.text
        r = await client.post("/api/tournaments", headers=headers, json={"name": "No Points Cup"})
        assert r.status_code == 402, r.text
        assert await _balance(client, headers) == 3
        counts = await _sql(
            "SELECT (SELECT COUNT(*) FROM matches WHERE created_by = :u), "
            "(SELECT COUNT(*) FROM tournaments WHERE created_by = :u)", {"u": user_id},
        )
        assert counts[0] == (0, 0)


async def test_tournament_toss_is_charged_once_and_refunded_on_delete(client):
    async with _new_user(client) as (user_id, headers):
        costs = (await client.get("/api/points", headers=headers)).json()["costs"]
        a, b = await _teams(client, headers)
        start = await _balance(client, headers)

        r = await client.post("/api/tournaments", headers=headers, json={"name": "Wallet Cup"})
        assert r.status_code == 200, r.text
        tournament_id = r.json()["id"]
        assert await _balance(client, headers) == start - costs["tournament"]

        r = await client.post("/api/matches", headers=headers, json={
            "tournament_id": tournament_id, "team_a_id": a, "team_b_id": b, "overs": 6,
        })
        assert r.status_code == 200, r.text
        match_id = r.json()["id"]
        assert await _balance(client, headers) == start - costs["tournament"]

        toss = {"toss_winner_id": a, "toss_decision": "bat"}
        results = await asyncio.gather(*[
            client.post(f"/api/matches/{match_id}/toss", headers=headers, json=toss) for _ in range(4)
        ])
        assert all(x.status_code == 200 for x in results), [x.text for x in results]
        after_toss = start - costs["tournament"] - costs["scheduled_match"]
        assert await _balance(client, headers) == after_toss

        r = await client.delete(f"/api/tournaments/{tournament_id}/matches/{match_id}", headers=headers)
        assert r.status_code == 200, r.text
        assert await _balance(client, headers) == after_toss + costs["scheduled_match"]
        refunds = await _sql(
            "SELECT COUNT(*) FROM point_transactions WHERE user_id = :u AND reason = 'refund'", {"u": user_id},
        )
        assert refunds[0][0] == 1
        assert await _ledger_is_consistent(user_id)


async def test_tournament_match_started_without_toss_is_still_charged_once(client):
    async with _new_user(client) as (user_id, headers):
        costs = (await client.get("/api/points", headers=headers)).json()["costs"]
        a, b = await _teams(client, headers)
        players = []
        for i in range(3):
            r = await client.post("/api/players", headers=headers, json={"first_name": f"NoToss{i}", "is_guest": True})
            assert r.status_code in (200, 201), r.text
            players.append(r.json()["id"])

        r = await client.post("/api/tournaments", headers=headers, json={"name": "No Toss Cup"})
        assert r.status_code == 200, r.text
        r = await client.post("/api/matches", headers=headers, json={
            "tournament_id": r.json()["id"], "team_a_id": a, "team_b_id": b, "overs": 6,
        })
        assert r.status_code == 200, r.text
        match_id = r.json()["id"]
        before = await _balance(client, headers)

        r = await client.post(f"/api/matches/{match_id}/start-innings", headers=headers, json={
            "batting_team_id": a, "striker_id": players[0], "non_striker_id": players[1], "bowler_id": players[2],
        })
        assert r.status_code == 200, r.text
        assert await _balance(client, headers) == before - costs["scheduled_match"]
        charges = await _sql(
            "SELECT COUNT(*) FROM point_transactions WHERE user_id = :u AND idempotency_key = :k",
            {"u": user_id, "k": f"scheduled_match_start:{match_id}"},
        )
        assert charges[0][0] == 1
        assert await _ledger_is_consistent(user_id)

        for table in ("partnerships", "batting_scorecards", "bowling_scorecards", "overs"):
            await _sql(f"DELETE FROM {table} WHERE innings_id IN (SELECT id FROM innings WHERE match_id = :m)", {"m": match_id})
        for table in ("match_events", "match_squads", "innings"):
            await _sql(f"DELETE FROM {table} WHERE match_id = :m", {"m": match_id})
        await _sql("DELETE FROM players WHERE id = ANY(:ids)", {"ids": players})


async def test_pack_purchase_is_idempotent_and_credited_once(client):
    async with _new_user(client) as (user_id, headers):
        overview = (await client.get("/api/points/overview", headers=headers)).json()
        pack = overview["packs"][0]
        start = overview["balance"]
        idem = {**headers, "Idempotency-Key": f"test-{random.random()}"}
        payload = {"kind": "pack", "item_id": pack["id"]}

        first = await client.post("/api/payments/orders", headers=idem, json=payload)
        second = await client.post("/api/payments/orders", headers=idem, json=payload)
        assert first.status_code == 200, first.text
        assert first.json()["id"] == second.json()["id"]
        order = first.json()
        assert order["amount_paise"] == pack["price_paise"]
        assert order["points"] == pack["total_points"]
        assert await _balance(client, headers) == start

        confirms = await asyncio.gather(*[
            client.post(f"/api/payments/orders/{order['id']}/demo-confirm", headers=headers) for _ in range(4)
        ])
        assert all(c.status_code == 200 and c.json()["status"] == "paid" for c in confirms), [c.text for c in confirms]
        assert await _balance(client, headers) == start + pack["total_points"]
        assert await _ledger_is_consistent(user_id)


async def test_order_of_another_user_cannot_be_read_or_confirmed(client):
    async with _new_user(client) as (_, owner), _new_user(client) as (_, other):
        pack = (await client.get("/api/points/overview", headers=owner)).json()["packs"][0]
        order = (await client.post("/api/payments/orders", headers=owner, json={"kind": "pack", "item_id": pack["id"]})).json()
        assert (await client.get(f"/api/payments/orders/{order['id']}", headers=other)).status_code == 404
        assert (await client.post(f"/api/payments/orders/{order['id']}/demo-confirm", headers=other)).status_code == 404
        assert (await client.post("/api/payments/orders", headers=owner, json={"kind": "pack", "item_id": 999999})).status_code == 404


async def test_plan_waives_costs_grants_bonus_and_stacks(client):
    async with _new_user(client) as (user_id, headers):
        overview = (await client.get("/api/points/overview", headers=headers)).json()
        plan = next(p for p in overview["plans"] if p["waives_costs"])
        start = overview["balance"]

        async def buy():
            o = (await client.post("/api/payments/orders", headers=headers, json={"kind": "plan", "item_id": plan["id"]})).json()
            c = await client.post(f"/api/payments/orders/{o['id']}/demo-confirm", headers=headers)
            assert c.status_code == 200, c.text

        await buy()
        summary = (await client.get("/api/points", headers=headers)).json()
        assert summary["subscription"]["plan_name"] == plan["name"]
        assert summary["balance"] == start + plan["bonus_points"]

        a, b = await _teams(client, headers)
        r = await client.post("/api/matches", headers=headers, json={"team_a_id": a, "team_b_id": b, "overs": 6})
        assert r.status_code == 200, r.text
        assert await _balance(client, headers) == start + plan["bonus_points"]
        txns = (await client.get("/api/points/transactions", headers=headers)).json()
        waived = next(t for t in txns if t["reason"] == "match_create")
        assert waived["delta"] == 0 and waived["waived"] == summary["costs"]["match"]

        await buy()
        rows = await _sql(
            "SELECT EXTRACT(EPOCH FROM (MAX(ends_at) - MIN(starts_at))) / 86400 FROM user_subscriptions "
            "WHERE user_id = :u AND status = 'active'", {"u": user_id},
        )
        assert round(float(rows[0][0])) == plan["period_days"] * 2
        assert await _ledger_is_consistent(user_id)


async def test_demo_ad_reward_rules(client, make_admin):
    async with _new_user(client) as (user_id, headers):
        make_admin(user_id)
        async with _settings(client, headers, ad_min_watch_seconds=30, ad_cooldown_seconds=0, ad_daily_limit=2):
            s = (await client.post("/api/points/ads/sessions", headers=headers)).json()
            early = await client.post(f"/api/points/ads/sessions/{s['nonce']}/complete", headers=headers)
            assert early.status_code == 400, early.text

        async with _settings(client, headers, ad_min_watch_seconds=0, ad_cooldown_seconds=0, ad_daily_limit=2):
            start = await _balance(client, headers)
            s = (await client.post("/api/points/ads/sessions", headers=headers)).json()
            results = await asyncio.gather(*[
                client.post(f"/api/points/ads/sessions/{s['nonce']}/complete", headers=headers) for _ in range(4)
            ])
            assert sorted(r.status_code for r in results) == [200, 409, 409, 409], [r.text for r in results]
            assert await _balance(client, headers) == start + s["reward_points"]

            s2 = (await client.post("/api/points/ads/sessions", headers=headers)).json()
            assert (await client.post(f"/api/points/ads/sessions/{s2['nonce']}/complete", headers=headers)).status_code == 200
            limited = await client.post("/api/points/ads/sessions", headers=headers)
            assert limited.status_code == 429, limited.text
            ads = (await client.get("/api/points/overview", headers=headers)).json()["ads"]
            assert ads["watched_today"] == 2 and ads["remaining_today"] == 0

        async with _settings(client, headers, ad_min_watch_seconds=0, ad_cooldown_seconds=600, ad_daily_limit=50):
            cooling = await client.post("/api/points/ads/sessions", headers=headers)
            assert cooling.status_code == 429 and "seconds" in cooling.json()["detail"]
        assert await _ledger_is_consistent(user_id)


async def test_ad_session_of_another_user_is_rejected(client, make_admin):
    async with _new_user(client) as (owner_id, owner), _new_user(client) as (_, other):
        make_admin(owner_id)
        async with _settings(client, owner, ad_min_watch_seconds=0, ad_cooldown_seconds=0):
            s = (await client.post("/api/points/ads/sessions", headers=owner)).json()
            r = await client.post(f"/api/points/ads/sessions/{s['nonce']}/complete", headers=other)
            assert r.status_code == 404


async def test_admin_api_requires_admin_and_drives_costs(client, make_admin):
    async with _new_user(client) as (user_id, headers):
        assert (await client.get("/api/admin/wallet/settings", headers=headers)).status_code == 403
        assert (await client.post(f"/api/admin/wallet/users/{user_id}/adjust", headers=headers,
                                  json={"delta": 999, "note": "self grant"})).status_code == 403
        make_admin(user_id)

        async with _settings(client, headers, cost_match=37):
            assert (await client.get("/api/points", headers=headers)).json()["costs"]["match"] == 37
            a, b = await _teams(client, headers)
            before = await _balance(client, headers)
            r = await client.post("/api/matches", headers=headers, json={"team_a_id": a, "team_b_id": b, "overs": 6})
            assert r.status_code == 200, r.text
            assert await _balance(client, headers) == before - 37

        before = await _balance(client, headers)
        r = await client.post(f"/api/admin/wallet/users/{user_id}/adjust", headers=headers,
                              json={"delta": 250, "note": "goodwill credit"})
        assert r.status_code == 200 and r.json()["balance"] == before + 250
        too_much = await client.post(f"/api/admin/wallet/users/{user_id}/adjust", headers=headers,
                                     json={"delta": -100000, "note": "over debit"})
        assert too_much.status_code == 402

        mismatches = (await client.get("/api/admin/wallet/reconcile", headers=headers)).json()["mismatches"]
        assert user_id not in [m["user_id"] for m in mismatches]


async def test_admin_catalog_edit_and_refund(client, make_admin):
    async with _new_user(client) as (user_id, headers):
        make_admin(user_id)
        code = f"test_{random.randint(100000, 999999)}"
        try:
            created = await client.post("/api/admin/wallet/packs", headers=headers, json={
                "code": code, "name": "Test Pack", "points": 40, "bonus_points": 2, "price_paise": 900,
            })
            assert created.status_code == 201, created.text
            pack_id = created.json()["id"]
            assert (await client.post("/api/admin/wallet/packs", headers=headers, json={
                "code": code, "name": "Dup", "points": 1, "price_paise": 100,
            })).status_code == 409
            updated = await client.put(f"/api/admin/wallet/packs/{pack_id}", headers=headers, json={"price_paise": 1200})
            assert updated.json()["price_paise"] == 1200
            packs = (await client.get("/api/points/overview", headers=headers)).json()["packs"]
            assert next(p for p in packs if p["id"] == pack_id)["price_paise"] == 1200

            start = await _balance(client, headers)
            order = (await client.post("/api/payments/orders", headers=headers, json={"kind": "pack", "item_id": pack_id})).json()
            assert order["amount_paise"] == 1200
            await client.post(f"/api/payments/orders/{order['id']}/demo-confirm", headers=headers)
            assert await _balance(client, headers) == start + 42

            refund = await client.post(f"/api/admin/wallet/orders/{order['id']}/refund", headers=headers)
            assert refund.status_code == 200 and refund.json()["status"] == "refunded"
            again = await client.post(f"/api/admin/wallet/orders/{order['id']}/refund", headers=headers)
            assert again.status_code == 200
            assert await _balance(client, headers) == start
            assert (await client.post(f"/api/payments/orders/{order['id']}/demo-confirm", headers=headers)).status_code == 409

            await client.put(f"/api/admin/wallet/packs/{pack_id}", headers=headers, json={"is_active": False})
            packs = (await client.get("/api/points/overview", headers=headers)).json()["packs"]
            assert pack_id not in [p["id"] for p in packs]
            assert (await client.post("/api/payments/orders", headers=headers, json={"kind": "pack", "item_id": pack_id})).status_code == 404
            assert await _ledger_is_consistent(user_id)
        finally:
            await _sql("DELETE FROM payment_orders WHERE item_code = :c", {"c": code})
            await _sql("DELETE FROM point_packs WHERE code = :c", {"c": code})
            from src.services.billing_service import BillingService
            await BillingService.invalidate_catalog()


async def test_razorpay_flow_with_signature_checks(client, monkeypatch):
    from src.services import billing_service, payment_gateway

    secret, webhook_secret = "test_secret", "test_webhook_secret"
    monkeypatch.setattr(payment_gateway, "RAZORPAY_KEY_ID", "rzp_test_key")
    monkeypatch.setattr(payment_gateway, "RAZORPAY_KEY_SECRET", secret)
    monkeypatch.setattr(payment_gateway, "RAZORPAY_WEBHOOK_SECRET", webhook_secret)
    monkeypatch.setattr(billing_service, "RAZORPAY_KEY_ID", "rzp_test_key")

    counter = {"n": 0}

    async def fake_create_order(amount_paise, currency, receipt, notes):
        counter["n"] += 1
        return f"order_test_{random.randint(10**9, 10**10)}_{counter['n']}"
    monkeypatch.setattr(payment_gateway.RazorpayGateway, "create_order", staticmethod(fake_create_order))

    def sign(key: str, message: bytes) -> str:
        return hmac.new(key.encode(), message, hashlib.sha256).hexdigest()

    async with _new_user(client) as (user_id, headers):
        overview = (await client.get("/api/points/overview", headers=headers)).json()
        assert overview["payments"]["provider"] == "razorpay"
        pack, start = overview["packs"][0], overview["balance"]

        order = (await client.post("/api/payments/orders", headers=headers, json={"kind": "pack", "item_id": pack["id"]})).json()
        assert order["provider"] == "razorpay" and "/api/payments/checkout/" in order["checkout_url"]
        assert (await client.post(f"/api/payments/orders/{order['id']}/demo-confirm", headers=headers)).status_code == 400
        page = await client.get(order["checkout_url"].split("http://test")[-1] if "http://test" in order["checkout_url"]
                                else "/api/payments/checkout/" + order["checkout_url"].rsplit("/", 1)[-1])
        assert page.status_code == 200 and "checkout.razorpay.com" in page.text

        rows = await _sql("SELECT provider_order_id FROM payment_orders WHERE id = :i", {"i": order["id"]})
        rzp_order = rows[0][0]
        form = {"razorpay_order_id": rzp_order, "razorpay_payment_id": "pay_test_1", "razorpay_signature": "bad"}
        bad = await client.post("/api/payments/razorpay/callback", data=form)
        assert bad.status_code == 400
        assert await _balance(client, headers) == start

        form["razorpay_signature"] = sign(secret, f"{rzp_order}|pay_test_1".encode())
        pay_id = f"pay_test_{random.randint(10**9, 10**10)}"
        form["razorpay_payment_id"] = pay_id
        form["razorpay_signature"] = sign(secret, f"{rzp_order}|{pay_id}".encode())
        good = await client.post("/api/payments/razorpay/callback", data=form)
        assert good.status_code == 200 and "successful" in good.text
        assert await _balance(client, headers) == start + pack["total_points"]

        event = {"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": pay_id, "order_id": rzp_order, "amount": pack["price_paise"]}}}}
        body = json.dumps(event).encode()
        unsigned = await client.post("/api/payments/razorpay/webhook", content=body, headers={"X-Razorpay-Signature": "nope"})
        assert unsigned.status_code == 400
        replay = await client.post("/api/payments/razorpay/webhook", content=body,
                                   headers={"X-Razorpay-Signature": sign(webhook_secret, body)})
        assert replay.status_code == 200 and replay.json()["status"] == "fulfilled"
        assert await _balance(client, headers) == start + pack["total_points"]

        order2 = (await client.post("/api/payments/orders", headers=headers, json={"kind": "pack", "item_id": pack["id"]})).json()
        rzp_order2 = (await _sql("SELECT provider_order_id FROM payment_orders WHERE id = :i", {"i": order2["id"]}))[0][0]
        pay2 = f"pay_test_{random.randint(10**9, 10**10)}"
        wrong_amount = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": pay2, "order_id": rzp_order2, "amount": 100}}}}).encode()
        r = await client.post("/api/payments/razorpay/webhook", content=wrong_amount,
                              headers={"X-Razorpay-Signature": sign(webhook_secret, wrong_amount)})
        assert r.json()["status"] == "amount_mismatch"
        captured = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": pay2, "order_id": rzp_order2, "amount": pack["price_paise"]}}}}).encode()
        r = await client.post("/api/payments/razorpay/webhook", content=captured,
                              headers={"X-Razorpay-Signature": sign(webhook_secret, captured)})
        assert r.json()["status"] == "fulfilled"
        assert await _balance(client, headers) == start + 2 * pack["total_points"]

        refunded = json.dumps({"event": "payment.refunded", "payload": {"payment": {"entity": {
            "id": pay2, "order_id": rzp_order2, "amount": pack["price_paise"],
            "amount_refunded": pack["price_paise"]}}}}).encode()
        r = await client.post("/api/payments/razorpay/webhook", content=refunded,
                              headers={"X-Razorpay-Signature": sign(webhook_secret, refunded)})
        assert r.json()["status"] == "reversed"
        assert await _balance(client, headers) == start + pack["total_points"]
        assert await _ledger_is_consistent(user_id)


async def test_admob_ssv_callback_verifies_signature_and_rewards_once(client, monkeypatch, make_admin):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from src.services import ad_reward_service, admob_verifier

    private_key = ec.generate_private_key(ec.SECP256R1())

    async def fake_keys(force: bool = False):
        return {"12345": private_key.public_key()}
    monkeypatch.setattr(admob_verifier, "_load_keys", fake_keys)
    monkeypatch.setattr(ad_reward_service, "ADMOB_SSV_ENABLED", True)

    def signed_query(user_id, nonce, txn):
        message = (f"ad_network=5450213213286189855&ad_unit=1234567890&custom_data={nonce}"
                   f"&reward_amount=1&reward_item=points&timestamp=1700000000000"
                   f"&transaction_id={txn}&user_id={user_id}")
        sig = private_key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
        return f"{message}&signature={base64.urlsafe_b64encode(sig).decode().rstrip('=')}&key_id=12345"

    async with _new_user(client) as (user_id, headers):
        make_admin(user_id)
        async with _settings(client, headers, ad_cooldown_seconds=0):
            start = await _balance(client, headers)
            s = (await client.post("/api/points/ads/sessions", headers=headers)).json()
            assert s["provider"] == "admob"
            assert (await client.post(f"/api/points/ads/sessions/{s['nonce']}/complete", headers=headers)).status_code == 403

            txn = f"txn{random.randint(10**9, 10**10)}"
            query = signed_query(user_id, s["nonce"], txn)
            tampered = query.replace(f"user_id={user_id}", f"user_id={user_id + 1}")
            assert (await client.get(f"/api/points/ads/admob/ssv?{tampered}")).status_code == 400
            assert await _balance(client, headers) == start

            assert (await client.get(f"/api/points/ads/admob/ssv?{query}")).status_code == 200
            assert (await client.get(f"/api/points/ads/admob/ssv?{query}")).status_code == 200
            assert await _balance(client, headers) == start + s["reward_points"]
            assert await _ledger_is_consistent(user_id)
