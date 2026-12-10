import pandas as pd

from envital_core.evacusense import PRIORITY_HINT, build_health_risk_payload, validate_payload
from envital_core.io import read_events


def test_payload_contract(result):
    a = result.alerts
    asof = a[a["kind"] == "physiological_deviation"]["end"].max()
    p = build_health_risk_payload(a, as_of=asof, active_within_min=24 * 60)
    assert validate_payload(p)
    assert p["integration_status"] == "interface_contract_only"
    assert p["people"], "expected at least one active person in 24h window"
    hints = [x["priority_hint"] for x in p["people"]]
    assert hints == sorted(hints, reverse=True)
    assert all(x["risk_tier"] in PRIORITY_HINT and x["indicators"] for x in p["people"])
    assert "not a triage decision" in " ".join(p["notes"])


def test_payload_empty_when_no_alerts():
    p = build_health_risk_payload(pd.DataFrame())
    assert validate_payload(p) and p["people"] == []


def test_read_events_maps_columns(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("time,user,heart_rate,rmssd,blood_oxygen,latitude,longitude\n2026-01-01T00:00:00Z,a,70,40,97,28.6,77.2\n")
    df = read_events(str(f))
    assert {"hr", "hrv", "spo2", "lat", "lon", "user_id", "timestamp"} <= set(df.columns)
    assert df["hr"].iloc[0] == 70
