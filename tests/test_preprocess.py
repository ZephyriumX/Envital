import numpy as np
import pandas as pd

from envital_core import Config
from envital_core.preprocess import hampel_mask, make_windows, mask_impossible, normalise_raw
from envital_core.simulator import drop_truth


def test_hampel_removes_isolated_spike_but_keeps_sustained_shift():
    x = np.full(120, 70.0) + np.random.default_rng(0).normal(0, 0.5, 120)
    x[30:32] = 180                      # 2-minute glitch
    x[60:100] += 25                     # genuine sustained shift
    m = hampel_mask(x, 7, 3.5, 3.0)
    assert m[30] and m[31]
    assert m[60:100].sum() <= 4         # the sustained shift is essentially preserved


def test_mask_impossible():
    df = normalise_raw(pd.DataFrame({"timestamp": ["2026-01-01T00:00:00Z"] * 3, "user_id": ["a", "a", "a"],
                                     "hr": [72, 0, 400], "spo2": [97, 40, 99]}).assign(
        timestamp=pd.date_range("2026-01-01", periods=3, freq="1min", tz="UTC")))
    out = mask_impossible(df)
    assert out["hr"].isna().tolist() == [False, True, True]
    assert out["spo2"].isna().tolist() == [False, True, False]


def test_aliases_and_dedupe():
    ts = pd.Timestamp("2026-01-01T00:00:00Z")
    df = pd.DataFrame({"ts": [ts, ts], "user": ["u", "u"], "heart_rate": [60, 61], "rmssd": [40, 41], "temperature": [30, 30],
                       "pm2.5": [10, 10], "latitude": [28.6, 28.6], "longitude": [77.2, 77.2]})
    out = normalise_raw(df)
    assert len(out) == 1 and out["hr"].iloc[0] == 61 and "hrv" in out and "pm25" in out


def test_windows_coverage_and_validity(sim):
    raw, _ = sim
    w = make_windows(drop_truth(raw), Config())
    assert {"hr_mean", "lnhrv_mean", "spo2_mean", "state", "valid", "coverage", "heat_excess", "pm_excess"} <= set(w.columns)
    assert w.groupby("user_id")["window_start"].apply(lambda s: s.is_monotonic_increasing).all()
    assert set(w["state"].unique()) <= {"sleep", "rest", "light", "vigorous", "recovery"}
    assert 0.85 < w["valid"].mean() <= 1.0
    # invalid windows are never silently filled
    assert w.loc[~w["valid"], "coverage"].max() < Config().min_window_coverage + 1e-9


def test_minute_grid_exposes_gaps():
    ts = pd.date_range("2026-01-01", periods=30, freq="1min", tz="UTC")
    df = pd.DataFrame({"timestamp": ts, "user_id": "u", "hr": 70.0, "lat": 28.6, "lon": 77.2})
    df = df[~df.index.isin(range(10, 20))]       # 10-minute dropout
    w = make_windows(df, Config())
    assert (~w["valid"]).sum() >= 1
