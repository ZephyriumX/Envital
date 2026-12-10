import re

import numpy as np
import pandas as pd

from envital_core import Config, DISCLAIMER
from envital_core.pipeline import run_pipeline
from envital_core.simulator import drop_truth

BANNED = re.compile(r"\b(hypox\w+|tachycardia|arrhythmia|infection|influenza|flu|covid|sepsis|fever|disease|diagnos(is|ed))\b", re.I)


def test_calibration_windows_are_not_scored(result):
    w = result.windows
    cal = w[w["phase"] == "calibration"]
    assert cal["S"].isna().all() and not cal["flag"].any()
    assert w.loc[w["phase"] == "scoring", "S"].notna().mean() > 0.8


def test_detects_most_planted_events(result, sim):
    _, events = sim
    a = result.alerts[result.alerts["kind"] == "physiological_deviation"]
    hit = 0
    for e in events.itertuples():
        x = a[(a["user_id"] == e.user_id) & (a["end"] >= e.start_ts - pd.Timedelta(minutes=30)) & (a["start"] <= e.end_ts + pd.Timedelta(minutes=30))]
        hit += len(x) > 0
    assert hit / len(events) >= 0.75


def test_pipeline_never_reads_ground_truth(sim):
    raw, _ = sim
    sub = raw[raw["user_id"] == "user_1"]
    r1 = run_pipeline(sub, Config(), with_association=False, with_recovery=False)
    r2 = run_pipeline(drop_truth(sub), Config(), with_association=False, with_recovery=False)
    pd.testing.assert_frame_equal(r1.windows.drop(columns=["tile_id"]).reset_index(drop=True), r2.windows.drop(columns=["tile_id"]).reset_index(drop=True))


def test_no_look_ahead(sim):
    """Scores for day d must not change when later days are removed (causal baselines)."""
    raw, _ = sim
    sub = raw[raw["user_id"] == "user_2"]
    full = run_pipeline(sub, Config(), with_association=False, with_recovery=False).windows
    cut_ts = sub["timestamp"].min() + pd.Timedelta(days=9)
    part = run_pipeline(sub[sub["timestamp"] < cut_ts], Config(), with_association=False, with_recovery=False).windows
    a = full[full["window_start"] < cut_ts - pd.Timedelta(days=1)].set_index("window_start")["S"]
    b = part[part["window_start"] < cut_ts - pd.Timedelta(days=1)].set_index("window_start")["S"]
    common = a.index.intersection(b.index)
    np.testing.assert_allclose(a.loc[common].fillna(-1), b.loc[common].fillna(-1), rtol=1e-6, atol=1e-6)


def test_explanations_are_non_diagnostic(result):
    for _, a in result.alerts.iterrows():
        ex = a["explanation"]
        text = " ".join([ex["headline"], ex["context"], ex["guidance"], *ex["details"], *ex["caveats"]])
        assert not BANNED.search(text), text
        assert ex["disclaimer"] == DISCLAIMER
        assert 0.0 <= a["confidence"]["score"] <= 1.0


def test_alert_structure_and_invariants(result):
    a = result.alerts
    assert len(a) > 0
    assert (a["end"] > a["start"]).all() and (a["opened_at"] >= a["start"]).all()
    assert a["tier"].isin(["INFO", "WATCH", "ELEVATED", "HIGH"]).all()
    act = a[a["kind"] == "physiological_deviation"]
    assert (act["n_flagged"] >= Config().persist_n).all() or act["guardrail"].any()
    assert (a["ctx_fraction"].between(0, 1)).all()


def test_alert_tier_labels_on_windows(result):
    w = result.windows
    assert set(w["alert_tier"].unique()) <= {"NONE", "INFO", "WATCH", "ELEVATED", "HIGH"}
    assert (w["alert_tier"] != "NONE").any()


def test_context_reduces_false_alerts(sim):
    """On the same data, context adjustment should not increase actionable alerts."""
    raw, events = sim
    a = run_pipeline(raw, Config(detector="stat", use_context=False), with_association=False, with_recovery=False).alerts
    b = run_pipeline(raw, Config(detector="stat", use_context=True), with_association=False, with_recovery=False).alerts
    na = (a["kind"] == "physiological_deviation").sum()
    nb = (b["kind"] == "physiological_deviation").sum()
    assert nb <= na
