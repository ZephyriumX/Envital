import asyncio

import httpx
import pytest

from backend.database import engine
from backend.main import app

EV = {"timestamp": "2026-12-01T10:00:00Z", "hr": 71, "spo2": 97, "steps": 3, "lat": 28.61, "lon": 77.2, "noise_db": 55}
ADMIN = {"username": "admin@example.com", "password": "admin-Pass-12345"}


def _h(tok):
    return {"Authorization": f"Bearer {tok}"}


async def _scenario():
    out = {}
    await engine.dispose()   # pooled asyncpg connections belong to the previous event loop
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=600) as c:
            out["health"] = (await c.get("/health")).json()
            # --- unauthenticated access is refused
            out["anon"] = {p: (await c.get(p)).status_code for p in ("/alerts", "/users", "/users/me/status", "/city_heatmap", "/clusters")}
            out["anon_ingest"] = (await c.post("/ingest_event", json=EV)).status_code
            # --- accounts
            r = await c.post("/auth/register", json={"email": "Alice@Example.com", "password": "alice-pass-123"})
            out["reg"] = r.status_code
            alice = r.json()["access_token"]
            out["reg_dup"] = (await c.post("/auth/register", json={"email": "alice@example.com", "password": "alice-pass-123"})).status_code
            out["reg_admin_email"] = (await c.post("/auth/register", json={"email": "ADMIN@example.com", "password": "takeover-pass-1"})).status_code
            out["reg_weak"] = (await c.post("/auth/register", json={"email": "w@example.com", "password": "aaaaaaaaaa"})).status_code
            out["login_bad"] = (await c.post("/auth/login", data={"username": "alice@example.com", "password": "wrong-password"})).status_code
            out["login_unknown"] = (await c.post("/auth/login", data={"username": "nobody@example.com", "password": "whatever-123"})).status_code
            alice = (await c.post("/auth/login", data={"username": "alice@example.com", "password": "alice-pass-123"})).json()["access_token"]
            me = (await c.get("/auth/me", headers=_h(alice))).json()
            out["me"] = me
            bob = (await c.post("/auth/register", json={"email": "bob@example.com", "password": "bob-pass-1234"})).json()["access_token"]
            admin = (await c.post("/auth/login", data=ADMIN)).json()["access_token"]
            out["tampered"] = (await c.get("/auth/me", headers=_h(alice[:-4] + "AAAA"))).status_code
            # --- ingest (JWT and device key)
            out["ingest1"] = (await c.post("/ingest_event", json=EV, headers=_h(alice))).json()
            out["ingest2"] = (await c.post("/ingest_event", json=EV, headers=_h(alice))).json()
            out["ingest_bob_same_ts"] = (await c.post("/ingest_event", json=EV, headers=_h(bob))).json()
            out["ingest_spoof"] = (await c.post("/ingest_event", json={**EV, "user_id": "user_1"}, headers=_h(alice))).status_code
            out["bad_ts"] = (await c.post("/ingest_event", json={**EV, "timestamp": "nope"}, headers=_h(alice))).status_code
            out["bad_lat"] = (await c.post("/ingest_event", json={**EV, "lat": 123}, headers=_h(alice))).status_code
            key = (await c.post("/auth/api-keys", json={"name": "watch"}, headers=_h(alice))).json()
            out["batch"] = (await c.post("/ingest_batch", json={"events": [EV, {**EV, "timestamp": "2026-12-01T10:01:00Z"}]},
                                         headers={"X-API-Key": key["api_key"]})).json()
            out["key_not_for_reads"] = (await c.get("/alerts", headers={"X-API-Key": key["api_key"]})).status_code
            out["keys"] = (await c.get("/auth/api-keys", headers=_h(alice))).json()
            out["revoke"] = (await c.delete(f"/auth/api-keys/{key['id']}", headers=_h(alice))).status_code
            out["revoked_key"] = (await c.post("/ingest_event", json=EV, headers={"X-API-Key": key["api_key"]})).status_code
            out["bad_key"] = (await c.post("/ingest_event", json=EV, headers={"X-API-Key": "evk_nope"})).status_code
            # --- admin-only
            out["seed_as_user"] = (await c.post("/demo/seed", params={"users": 3, "days": 12, "seed": 5}, headers=_h(alice))).status_code
            out["seed"] = (await c.post("/demo/seed", params={"users": 3, "days": 12, "seed": 5}, headers=_h(admin))).json()
            out["alice_events_survive_seed"] = (await c.post("/ingest_event", json=EV, headers=_h(alice))).json()
            out["users_as_user"] = (await c.get("/users", headers=_h(alice))).status_code
            out["users"] = (await c.get("/users", headers=_h(admin))).json()
            out["evac_as_user"] = (await c.get("/evacusense/health_risk", headers=_h(alice))).status_code
            # --- ownership
            out["alerts"] = (await c.get("/alerts", params={"min_tier": "WATCH", "limit": 50}, headers=_h(admin))).json()
            aid = out["alerts"]["alerts"][0]["alert_id"]
            out["alert"] = (await c.get(f"/alerts/{aid}", headers=_h(admin))).json()
            out["alert_other_user"] = (await c.get(f"/alerts/{aid}", headers=_h(alice))).status_code
            out["alerts_alice"] = (await c.get("/alerts", headers=_h(alice))).json()
            out["alerts_alice_spoof"] = (await c.get("/alerts", params={"user_id": "user_1"}, headers=_h(alice))).status_code
            out["status_other"] = (await c.get("/users/user_1/status", headers=_h(alice))).status_code
            out["status"] = (await c.get("/users/user_1/status", headers=_h(admin))).json()
            out["timeline"] = (await c.get("/users/user_1/timeline", params={"hours": 6}, headers=_h(admin))).json()
            out["recovery"] = (await c.get("/users/user_1/recovery", headers=_h(admin))).json()
            out["heatmap"] = (await c.get("/city_heatmap", headers=_h(admin))).json()
            out["heatmap_user"] = (await c.get("/city_heatmap", headers=_h(alice))).json()
            tile = out["heatmap"]["features"][0]["properties"]["h3_index"]
            out["region_admin"] = (await c.get(f"/regions/{tile}", headers=_h(admin))).json()
            out["region_user"] = (await c.get(f"/regions/{tile}", headers=_h(alice)))
            out["region_bad"] = (await c.get("/regions/not-a-cell", headers=_h(admin))).status_code
            out["region_anon"] = (await c.get(f"/regions/{tile}")).status_code
            out["points"] = (await c.get("/points", params={"min_tier": 2}, headers=_h(admin))).json()
            out["points_user"] = (await c.get("/points", headers=_h(alice))).json()
            out["clusters"] = (await c.get("/clusters", headers=_h(admin))).json()
            out["env"] = (await c.get("/analysis/environment", headers=_h(alice))).json()
            out["evac"] = (await c.get("/evacusense/health_risk", params={"active_within_min": 1440}, headers=_h(admin))).json()
            out["missing_alert"] = (await c.get("/alerts/does-not-exist", headers=_h(admin))).status_code
            out["analyze_own"] = (await c.post("/analyze", headers=_h(alice))).json()
            out["env_after_user_analyze"] = (await c.get("/analysis/environment", headers=_h(alice))).status_code
            out["analyze_other"] = (await c.post("/analyze", params={"user_id": "user_1"}, headers=_h(alice))).status_code
            # --- password change revokes old tokens; account deletion removes data
            r = await c.post("/auth/change-password", json={"current_password": "bob-pass-1234", "new_password": "bob-new-pass-99"}, headers=_h(bob))
            out["pw_change"] = r.status_code
            out["old_token_after_pw_change"] = (await c.get("/auth/me", headers=_h(bob))).status_code
            bob2 = r.json()["access_token"]
            out["delete_wrong_pw"] = (await c.request("DELETE", "/auth/me", json={"password": "nope"}, headers=_h(bob2))).status_code
            out["delete"] = (await c.request("DELETE", "/auth/me", json={"password": "bob-new-pass-99"}, headers=_h(bob2))).json()
            out["deleted_token"] = (await c.get("/auth/me", headers=_h(bob2))).status_code
            # --- headers and limits
            r = await c.get("/config")
            out["headers"] = dict(r.headers)
            out["too_large"] = (await c.post("/ingest_batch", content=b"x", headers={**_h(alice), "content-length": str(50 * 1024 * 1024)})).status_code
    return out


@pytest.fixture(scope="module")
def api():
    return asyncio.run(_scenario())


def test_auth_required(api):
    assert all(code == 401 for code in api["anon"].values()), api["anon"]
    assert api["anon_ingest"] == 401
    assert api["tampered"] == 401


def test_accounts(api):
    assert api["reg"] == 201 and api["reg_dup"] == 409 and api["reg_weak"] == 422
    assert api["reg_admin_email"] == 409          # nobody can pre-register the configured admin address
    assert api["login_bad"] == 401 and api["login_unknown"] == 401
    assert api["me"]["email"] == "alice@example.com" and api["me"]["is_admin"] is False
    assert api["pw_change"] == 200 and api["old_token_after_pw_change"] == 401
    assert api["delete_wrong_pw"] == 401
    assert api["delete"]["status"] == "deleted" and api["delete"]["deleted_rows"]["raw_events"] == 1
    assert api["deleted_token"] == 401


def test_health_and_ingest(api):
    assert api["health"]["status"] == "ok" and api["health"]["database"] == "ok"
    assert api["ingest1"]["status"] == "ok" and api["ingest2"]["status"] == "duplicate_ignored"
    assert api["ingest_bob_same_ts"]["status"] == "ok"           # ids are namespaced per user
    assert api["ingest_spoof"] == 403
    assert api["bad_ts"] == 400 and api["bad_lat"] == 422


def test_device_keys(api):
    assert api["batch"]["inserted"] == 1 and api["batch"]["duplicates_ignored"] == 1
    assert api["key_not_for_reads"] == 401
    assert api["keys"]["keys"][0]["prefix"] and "api_key" not in api["keys"]["keys"][0]
    assert api["revoke"] == 200 and api["revoked_key"] == 401 and api["bad_key"] == 401


def test_admin_only(api):
    assert api["seed_as_user"] == 403 and api["users_as_user"] == 403 and api["evac_as_user"] == 403
    assert api["seed"]["status"] == "ok" and api["seed"]["alerts_actionable"] > 0
    assert {"user_1", "user_2", "user_3"} <= {u["user_id"] for u in api["users"]["users"]}
    assert api["alice_events_survive_seed"]["status"] == "duplicate_ignored"   # demo reset never touches real users


def test_ownership(api):
    assert api["alert_other_user"] == 404 and api["alerts_alice_spoof"] == 403 and api["status_other"] == 403
    assert all(a["user_id"] == api["me"]["id"] for a in api["alerts_alice"]["alerts"])
    assert all(f["properties"]["user_id"] == api["me"]["id"] for f in api["points_user"]["features"])
    assert api["env_after_user_analyze"] == 200   # a user's own re-analysis keeps population results
    assert api["analyze_other"] == 403 and api["analyze_own"]["users"] in (0, 1)


def test_alert_endpoints_carry_explanations(api):
    assert api["alerts"]["count"] > 0 and "disclaimer" in api["alerts"]
    a = api["alert"]
    assert a["explanation"]["disclaimer"] and a["metrics"] and a["confidence"]["label"] in ("low", "medium", "high")
    assert api["missing_alert"] == 404


def test_user_endpoints(api):
    assert api["status"]["current_tier"] in ("NONE", "INFO", "WATCH", "ELEVATED", "HIGH")
    assert len(api["timeline"]["windows"]) > 10
    assert any(n["status"] == "ok" for n in api["recovery"]["nights"])


def test_geo_endpoints(api):
    f = api["heatmap"]["features"]
    assert f and f[0]["geometry"]["type"] == "Polygon" and "max_tier" in f[0]["properties"]
    assert all(t["properties"]["users"] >= 2 for t in api["heatmap_user"]["features"])   # k-anonymity
    assert len(api["heatmap_user"]["features"]) <= len(f)
    assert all(t["properties"]["count"] % 10 == 0 for t in api["heatmap_user"]["features"])   # coarsened
    assert api["points"]["type"] == "FeatureCollection"
    assert api["clusters"]["type"] == "FeatureCollection"


def test_region_detail(api):
    r = api["region_admin"]
    assert r["region"]["windows"] > 0 and r["city"]["windows"] >= r["region"]["windows"]
    assert len(r["hourly"]) == 24 and 0 <= (r["region"]["flagged_share"] or 0) <= 1
    assert len(r["neighbours"]) == 6
    assert "flagged_share" in api["heatmap"]["features"][0]["properties"]
    assert api["region_user"].status_code in (200, 404)           # 404 when the tile is below the k-anonymity floor
    if api["region_user"].status_code == 200:
        assert api["region_user"].json()["region"]["windows"] % 10 == 0
    assert api["region_bad"] == 422 and api["region_anon"] == 401


def test_research_and_interop(api):
    assert api["env"]["table"] and "Associations only" in api["env"]["caveat"]
    assert api["evac"]["integration_status"] == "interface_contract_only"


def test_security_headers_and_limits(api):
    h = api["headers"]
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert "default-src 'none'" in h["content-security-policy"] and h["x-request-id"]
    assert api["too_large"] == 413
