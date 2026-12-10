"""Evaluation harness on labeled synthetic data (event-level and window-level metrics).

All numbers describe behaviour on the *simulator's* assumptions (see simulator.py); they are a
test-bench for design decisions (does persistence reduce false alerts? does context help?),
not clinical performance claims.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from .config import Config
from .pipeline import run_pipeline
from .simulator import generate_dataset

TOL_BEFORE = pd.Timedelta(minutes=30)   # alert may start up to 30 min before an event (ramp / tolerance)
TOL_AFTER = pd.Timedelta(minutes=30)


def window_truth(raw: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    g = raw[["timestamp", "user_id", "gt_event", "gt_artifact", "gt_ctx_episode", "gt_activity"]].copy()
    g["window_start"] = g["timestamp"].dt.floor(f"{cfg.window_minutes}min")
    g["vig"] = g["gt_activity"].isin(["vigorous"]).astype(float)
    t = (
        g.groupby(["user_id", "window_start"])
        .agg(gt_event=("gt_event", "mean"), gt_art=("gt_artifact", "max"), gt_ctx=("gt_ctx_episode", "mean"), gt_vig=("vig", "max"))
        .reset_index()
    )
    return t


def naive_alerts(windows: pd.DataFrame, cfg: Config, hr_thr: float = 100.0, spo2_thr: float = 94.0) -> pd.DataFrame:
    """Baseline for comparison: fixed population thresholds on single readings (HR>100 or SpO2<94)."""
    rows = []
    for uid, g in windows[windows["phase"] == "scoring"].groupby("user_id"):
        g = g.sort_values("window_start").reset_index(drop=True)
        f = ((g["hr_mean"] > hr_thr) | (g["spo2_mean"] < spo2_thr)).to_numpy() & g["valid"].to_numpy()
        i = 0
        while i < len(g):
            if f[i]:
                j = i
                while j + 1 < len(g) and f[j + 1]:
                    j += 1
                rows.append({"user_id": uid, "kind": "physiological_deviation", "tier": "WATCH",
                             "start": g["window_start"].iloc[i], "end": g["window_end"].iloc[j],
                             "opened_at": g["window_end"].iloc[i], "n_flagged": j - i + 1})
                i = j + 1
            else:
                i += 1
    return pd.DataFrame(rows)


def score_alerts(alerts: pd.DataFrame, events: pd.DataFrame, truth_w: pd.DataFrame, n_user_days: float,
                 windows: pd.DataFrame, cfg: Config) -> Dict:
    act = alerts[alerts["kind"] == "physiological_deviation"] if len(alerts) else alerts
    info = alerts[alerts["kind"] == "context_associated_shift"] if len(alerts) and "kind" in alerts else pd.DataFrame()
    ev = events.copy()
    ev = ev[ev["start_ts"] >= windows["window_start"].min()]
    detected, lat, per_type = [], [], {}
    for _, e in ev.iterrows():
        a = act[(act["user_id"] == e["user_id"])] if len(act) else act
        hit = a[(a["end"] >= e["start_ts"] - TOL_BEFORE) & (a["start"] <= e["end_ts"] + TOL_AFTER)] if len(a) else a
        ok = len(hit) > 0
        detected.append(ok)
        per_type.setdefault(e["event_type"], []).append(ok)
        if ok:
            opened = hit["opened_at"].min()
            lat.append(max(0.0, (opened - e["start_ts"]).total_seconds() / 60.0))
    # false alerts: actionable alerts overlapping no event (with tolerance)
    n_false = 0
    cause = {"context": 0, "artifact": 0, "activity": 0, "other": 0}
    tier_false: Dict[str, int] = {}
    tier_true: Dict[str, int] = {}
    tw = truth_w.set_index(["user_id", "window_start"])
    for _, a in (act.iterrows() if len(act) else []):
        evu = ev[ev["user_id"] == a["user_id"]]
        overl = ((evu["end_ts"] + TOL_AFTER >= a["start"]) & (evu["start_ts"] - TOL_BEFORE <= a["end"])).any() if len(evu) else False
        if overl:
            tier_true[a["tier"]] = tier_true.get(a["tier"], 0) + 1
            continue
        n_false += 1
        tier_false[a["tier"]] = tier_false.get(a["tier"], 0) + 1
        seg = truth_w[(truth_w["user_id"] == a["user_id"]) & (truth_w["window_start"] >= a["start"]) & (truth_w["window_start"] < a["end"])]
        if len(seg) == 0:
            cause["other"] += 1
        elif seg["gt_ctx"].mean() >= 0.5:
            cause["context"] += 1
        elif seg["gt_art"].mean() >= 0.2:
            cause["artifact"] += 1
        elif seg["gt_vig"].mean() >= 0.2:
            cause["activity"] += 1
        else:
            cause["other"] += 1
    # window-level (inside any actionable alert vs true event)
    sw = windows[windows["phase"] == "scoring"][["user_id", "window_start", "window_end"]].merge(truth_w, on=["user_id", "window_start"], how="left")
    sw["in_alert"] = False
    for _, a in (act.iterrows() if len(act) else []):
        m = (sw["user_id"] == a["user_id"]) & (sw["window_start"] >= a["start"]) & (sw["window_end"] <= a["end"])
        sw.loc[m, "in_alert"] = True
    y = (sw["gt_event"].fillna(0) >= 0.5).to_numpy()
    p = sw["in_alert"].to_numpy()
    tp, fp, fn = int((y & p).sum()), int((~y & p).sum()), int((y & ~p).sum())
    prec = tp / (tp + fp) if tp + fp else np.nan
    rec = tp / (tp + fn) if tp + fn else np.nan
    f1 = 2 * prec * rec / (prec + rec) if prec and rec and (prec + rec) > 0 else np.nan
    return {
        "events": int(len(ev)),
        "events_detected": int(sum(detected)),
        "event_recall": float(np.mean(detected)) if detected else np.nan,
        "median_latency_min": float(np.median(lat)) if lat else np.nan,
        "alerts": int(len(act)),
        "false_alerts": int(n_false),
        "false_alerts_per_user_day": n_false / max(n_user_days, 1e-9),
        "alerts_per_user_day": len(act) / max(n_user_days, 1e-9),
        "false_cause_context": cause["context"], "false_cause_artifact": cause["artifact"],
        "false_cause_activity": cause["activity"], "false_cause_other": cause["other"],
        "false_watch": tier_false.get("WATCH", 0), "false_elevated_plus": tier_false.get("ELEVATED", 0) + tier_false.get("HIGH", 0),
        "true_watch": tier_true.get("WATCH", 0), "true_elevated_plus": tier_true.get("ELEVATED", 0) + tier_true.get("HIGH", 0),
        "info_alerts": int(len(info)),
        "window_precision": prec, "window_recall": rec, "window_f1": f1,
        "per_type": {k: (float(np.mean(v)), len(v)) for k, v in per_type.items()},
    }


@dataclass
class Dataset:
    seed: int
    raw: pd.DataFrame
    events: pd.DataFrame


def make_datasets(seeds: Iterable[int], n_users: int = 6, days: int = 14, **sim_kwargs) -> List[Dataset]:
    out = []
    for s in seeds:
        raw, ev, _ = generate_dataset(n_users, days, seed=s, **sim_kwargs)
        out.append(Dataset(s, raw, ev))
    return out


def evaluate_config(datasets: List[Dataset], cfg: Config, mode: str = "pipeline", seed_cache: Optional[Dict] = None) -> Dict:
    """Aggregate metrics over datasets for one configuration (mode: 'pipeline' | 'naive')."""
    per_seed = []
    for d in datasets:
        key = (d.seed, mode, repr(cfg.to_dict()))
        if seed_cache is not None and key in seed_cache:
            per_seed.append(seed_cache[key]); continue
        res = run_pipeline(d.raw, cfg, with_association=False, with_recovery=False, seed=d.seed)
        tw = window_truth(d.raw, cfg)
        n_user_days = (res.windows["phase"] == "scoring").sum() / (1440.0 / cfg.window_minutes)
        alerts = naive_alerts(res.windows, cfg) if mode == "naive" else res.alerts
        r = score_alerts(alerts, d.events, tw, n_user_days, res.windows, cfg)
        if seed_cache is not None:
            seed_cache[key] = r
        per_seed.append(r)
    return aggregate(per_seed)


def wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson 95% interval for a binomial proportion."""
    if n == 0:
        return (np.nan, np.nan)
    p = k / n
    den = 1 + z ** 2 / n
    c = (p + z ** 2 / (2 * n)) / den
    h = z * np.sqrt(p * (1 - p) / n + z ** 2 / (4 * n ** 2)) / den
    return (float(c - h), float(c + h))


def aggregate(per_seed: List[Dict]) -> Dict:
    agg: Dict = {}
    n_ev = sum(r["events"] for r in per_seed)
    agg["events"] = n_ev
    # pooled event recall (every event counts once)
    n_det = sum(r["events_detected"] for r in per_seed)
    agg["events_detected"] = n_det
    agg["event_recall"] = float(n_det / max(n_ev, 1))
    agg["event_recall_ci"] = wilson(n_det, n_ev)
    for k in ["median_latency_min", "false_alerts_per_user_day", "alerts_per_user_day", "window_precision", "window_recall", "window_f1"]:
        v = np.array([r[k] for r in per_seed], dtype=float)
        agg[k] = float(np.nanmean(v)) if np.isfinite(v).any() else np.nan
        agg[k + "_sd"] = float(np.nanstd(v)) if np.isfinite(v).any() else np.nan
    for k in ["alerts", "false_alerts", "false_cause_context", "false_cause_artifact", "false_cause_activity", "false_cause_other",
              "false_watch", "false_elevated_plus", "true_watch", "true_elevated_plus", "info_alerts"]:
        agg[k] = int(sum(r[k] for r in per_seed))
    types: Dict[str, List[float]] = {}
    for r in per_seed:
        for t, (rate, n) in r["per_type"].items():
            types.setdefault(t, []).extend([rate] * n)
    agg["per_type_recall"] = {t: (float(np.mean(v)), len(v)) for t, v in types.items()}
    agg["per_seed"] = per_seed
    return agg


def ablation_table(datasets: List[Dataset], base: Config, cache: Optional[Dict] = None) -> pd.DataFrame:
    variants: List[Tuple[str, Config, str]] = [
        ("A. Fixed thresholds, single reading (HR>100 or SpO2<94)", base, "naive"),
        ("B. Personal baseline z-score, no persistence, no context", base.with_updates(detector="stat", use_persistence=False, use_context=False), "pipeline"),
        ("C. + persistence (N-of-M)", base.with_updates(detector="stat", use_persistence=True, use_context=False), "pipeline"),
        ("D. + context adjustment", base.with_updates(detector="stat", use_persistence=True, use_context=True), "pipeline"),
        ("E. + Isolation Forest agreement (full system)", base.with_updates(detector="ensemble", use_persistence=True, use_context=True), "pipeline"),
    ]
    rows = []
    for name, cfg, mode in variants:
        t0 = time.time()
        a = evaluate_config(datasets, cfg, mode, cache)
        rows.append({
            "variant": name,
            "event_recall": a["event_recall"],
            "event_recall_ci_lo": a["event_recall_ci"][0],
            "event_recall_ci_hi": a["event_recall_ci"][1],
            "events": a["events"],
            "median_latency_min": a["median_latency_min"],
            "alerts/user/day": a["alerts_per_user_day"],
            "false_alerts/user/day": a["false_alerts_per_user_day"],
            "false_alerts/user/day_sd": a["false_alerts_per_user_day_sd"],
            "window_precision": a["window_precision"],
            "window_recall": a["window_recall"],
            "window_f1": a["window_f1"],
            "false_from_context": a["false_cause_context"],
            "false_from_artifact": a["false_cause_artifact"],
            "false_from_activity": a["false_cause_activity"],
            "false_other": a["false_cause_other"],
            "info_alerts": a["info_alerts"],
            "secs": round(time.time() - t0, 1),
        })
    return pd.DataFrame(rows)
