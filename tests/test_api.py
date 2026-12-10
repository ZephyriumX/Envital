import asyncio

import httpx
import pytest

from backend.main import app

EV = {"timestamp": "2026-12-01T10:00:00Z", "user_id": "api_user", "hr": 71, "spo2": 97, "steps": 3, "lat": 28.61, "lon": 77.2, "noise_db": 55}


async def _scenario():
    out = {}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=600) as c:
            out["health"] = (await c.get("/health")).json()
            out["ingest1"] = (await c.post("/ingest_event", json=EV)).json()
            out["ingest2"] = (await c.post("/ingest_event", json=EV)).json()
            out["bad_ts"] = (await c.post("/ingest_event", json={**EV, "timestamp": "nope"})).status_code
            out["bad_lat"] = (await c.post("/ingest_event", json={**EV, "lat": 123})).status_code
            out["batch"] = (await c.post("/ingest_batch", json={"events": [EV, {**EV, "timestamp": "2026-12-01T10:01:00Z"}]})).json()
            out["seed"] = (await c.post("/demo/seed", params={"users": 3, "days": 12, "seed": 5})).json()
            out["users"] = (await c.get("/users")).json()
            out["alerts"] = (await c.get("/alerts", params={"min_tier": "WATCH", "limit": 50})).json()
            aid = out["alerts"]["alerts"][0]["alert_id"]
            out["alert"] = (await c.get(f"/alerts/{aid}")).json()
            out["status"] = (await c.get("/users/user_1/status")).json()
            out["timeline"] = (await c.get("/users/user_1/timeline", params={"hours": 6})).json()
            out["recovery"] = (await c.get("/users/user_1/recovery")).json()
            out["heatmap"] = (await c.get("/city_heatmap")).json()
            out["points"] = (await c.get("/points", params={"min_tier": 2})).json()
            out["clusters"] = (await c.get("/clusters")).json()
            out["env"] = (await c.get("/analysis/environment")).json()
            out["evac"] = (await c.get("/evacusense/health_risk", params={"active_within_min": 1440})).json()
            out["missing_alert"] = (await c.get("/alerts/does-not-exist")).status_code
    return out


@pytest.fixture(scope="module")
def api():
    return asyncio.run(_scenario())


def test_health_and_ingest(api):
    assert api["health"]["status"] == "ok"
    assert api["ingest1"]["status"] == "ok" and api["ingest2"]["status"] == "duplicate_ignored"
    assert api["bad_ts"] == 400 and api["bad_lat"] == 422
    assert api["batch"]["inserted"] == 1 and api["batch"]["duplicates_ignored"] == 1


def test_seed_and_analysis(api):
    assert api["seed"]["status"] == "ok" and api["seed"]["alerts_actionable"] > 0
    assert len(api["users"]["users"]) == 3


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
    assert api["points"]["type"] == "FeatureCollection"
    assert api["clusters"]["type"] == "FeatureCollection"


def test_research_and_interop(api):
    assert api["env"]["table"] and "Associations only" in api["env"]["caveat"]
    assert api["evac"]["integration_status"] == "interface_contract_only"
