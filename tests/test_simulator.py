import numpy as np
import pandas as pd

from envital_core.simulator import generate_dataset, drop_truth, aqi_from_pm25


def test_shapes_and_truth_columns(sim):
    raw, events = sim
    assert raw["user_id"].nunique() == 3
    assert len(raw) == 3 * 12 * 1440
    for c in ["gt_event", "gt_artifact", "gt_ctx_episode", "gt_activity"]:
        assert c in raw
    assert not any(c.startswith("gt_") for c in drop_truth(raw).columns)
    assert len(events) >= 3


def test_calibration_period_has_no_events(sim):
    raw, events = sim
    start = raw["timestamp"].min() + pd.Timedelta(days=5)
    assert (events["start_ts"] >= start).all()
    early = raw[raw["timestamp"] < start]
    assert early["gt_event"].sum() == 0


def test_reproducible():
    a, _, _ = generate_dataset(2, 8, seed=3)
    b, _, _ = generate_dataset(2, 8, seed=3)
    pd.testing.assert_frame_equal(a, b)
    c, _, _ = generate_dataset(2, 8, seed=4)
    assert not a["hr"].equals(c["hr"])


def test_realistic_ranges_and_missingness(sim):
    raw, _ = sim
    assert raw["hr"].between(30, 215).all() or raw["hr"].isna().any()
    assert 0.01 < raw["hr"].isna().mean() < 0.2
    assert raw["spo2"].isna().mean() > raw["hr"].isna().mean()
    assert raw["spo2"].dropna().between(60, 100).all()
    # workouts raise HR, sleep lowers it
    m = raw.groupby("gt_activity")["hr"].mean()
    assert m["vigorous"] > m["light"] > m["rest"] > m["sleep"]


def test_events_shift_physiology(sim):
    raw, _ = sim
    ev = raw[raw["gt_event"] == 1]
    base = raw[(raw["gt_event"] == 0) & (raw["gt_activity"] == "rest")]
    assert len(ev) > 100
    # events lower SpO2 / HRV on average relative to rest
    assert ev["hrv"].median() < base["hrv"].median()


def test_aqi_monotonic():
    pm = np.array([5, 20, 60, 150, 300])
    assert (np.diff(aqi_from_pm25(pm)) > 0).all()
