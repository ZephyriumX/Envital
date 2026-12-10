"""Plain-language helpers behind the dashboard."""
import math

import pandas as pd

from dashboard import insights as ins


def test_place_name_near_and_fallback():
    assert ins.place_name(28.652, 77.191) == "near Karol Bagh"
    assert ins.place_name(19.07, 72.88).startswith("around ")
    assert ins.place_name(None, None) == "an unknown place"


def test_whats_off_orders_by_strength_and_skips_small_changes():
    d = {"metrics": {"hr": {"observed": 77, "expected": 65, "z_raw": 4.4},
                     "lnhrv": {"observed": 55, "expected": 57, "z_raw": 0.8},
                     "spo2": {"observed": 91.4, "expected": 98.0, "z_raw": 10.9}}}
    off = ins.whats_off(d)
    assert [o["metric"] for o in off] == ["spo2", "hr"]
    assert "lower" in off[0]["text"] and "91.4" in off[0]["text"]


def test_actions_escalate_with_tier_and_guardrail():
    high = ins.actions_for("HIGH", metrics=["spo2"], env={"pm25": 120, "ambient_temp": 37})
    assert high[0]["title"].startswith("Consider a quick check")
    titles = {a["title"] for a in high}
    assert {"Re-check your blood oxygen", "Protect yourself from the air", "Stay cool"} <= titles
    assert len(high) <= 5
    assert ins.actions_for("WATCH", guardrail=True)[0]["title"].startswith("Consider a quick check")
    calm = ins.actions_for("NONE")
    assert calm[0]["title"] == "Keep your habits"


def test_person_status_levels():
    assert ins.person_status(pd.DataFrame())["tier"] == "NONE"
    info = pd.DataFrame({"tier": ["INFO"], "kind": ["context_associated_shift"], "start": [pd.Timestamp("2026-10-10", tz="UTC")]})
    assert ins.person_status(info)["tier"] == "INFO"
    mixed = pd.DataFrame({"tier": ["WATCH", "HIGH", "INFO"], "kind": ["x"] * 3,
                          "start": pd.to_datetime(["2026-10-10", "2026-10-11", "2026-10-12"], utc=True)})
    s = ins.person_status(mixed)
    assert s["tier"] == "HIGH" and "2 stretches" in s["text"]


def test_recovery_contributions_sum_to_score():
    comps = {"hrv": {"value": 72, "usual": 75, "z_favourable": -0.17, "weight": 0.4},
             "rhr": {"value": 51, "usual": 53, "z_favourable": 0.52, "weight": 0.3},
             "sleep": {"value": 350.0, "usual": 425.0, "z_favourable": -1.4, "weight": 0.2},
             "spo2": {"value": 97.4, "usual": 97.4, "z_favourable": 0.0, "weight": 0.1}}
    z = sum(v["weight"] * v["z_favourable"] for v in comps.values())
    score = 100 * 0.5 * (1 + math.erf(z / math.sqrt(0.3) / math.sqrt(2)))
    parts = ins.recovery_contributions(comps, score)
    assert abs(sum(p["points"] for p in parts) - (score - 50)) < 0.3
    by = {p["key"]: p["points"] for p in parts}
    assert by["sleep"] < by["hrv"] < 0 < by["rhr"] and by["spo2"] == 0
    assert "Pulling it down" in ins.recovery_story(score, parts)
    assert any("bed" in t["title"] for t in ins.recovery_tips(parts, score))


def test_region_story_compares_with_city():
    p = {"region": {"flagged_share": 0.08, "avg_pm25": 120, "avg_temp": 31, "windows": 900, "users": 1},
         "city": {"flagged_share": 0.02, "avg_pm25": 80, "avg_temp": 30},
         "hourly": [{"hour": 3, "windows": 10, "flagged_share": 0.3}, {"hour": 14, "windows": 10, "flagged_share": 0.1}]}
    s = ins.region_story(p, "near Saket")
    assert "4.0×" in s and "higher than" in s and "03:00" in s and "rough" in s


def test_chart_stories_handle_data():
    t = pd.date_range("2026-10-10", periods=4, freq="5min", tz="UTC")
    d = pd.DataFrame({"t": t, "hr": [60, 62, 90, 61], "exp_hr": [60] * 4, "sig_hr": [3] * 4, "spo2": [97, 93, 92, 97],
                      "S": [0.5, 1, 4, 0.2], "temp": [30, 31, 36, 32], "pm25": [40, 60, 100, 50], "hrv": [50] * 4})
    assert "75%" in ins.hr_story(d)
    assert "10 minutes" in ins.spo2_story(d)
    assert "25%" in ins.score_story(d)
    assert "PM2.5" in ins.env_story(d)


def test_wording_is_plain_and_explains_numbers():
    d = {"metrics": {"hr": {"observed": 64, "expected": 55, "z_raw": 3.1}}, "state_mix": {"sleep": 0.9, "rest": 0.1},
         "duration_min": 480}
    text = ins.whats_off(d)[0]["text"]
    assert "while you slept" in text and "extra beats every minute" in text and "usually around 55" in text
    assert "robust" not in text and "SD" not in text
    assert ins.friendly_headline(d) == "Your heart rate was different from your usual for about 8 hours while you slept."
    assert "beats/min higher" in ins.chart_note(1, d, "hr") and ins.chart_note(1, d, "spo2") == ""
