"""Persistence checks, alert episodes, severity tiers and confidence.

An isolated flagged window never produces an alert.  An alert *opens* when at least
``persist_n`` of the last ``persist_m`` valid windows are flagged, and *closes* after
``close_after`` consecutive unflagged valid windows (hysteresis) or a long data gap.
Missing / low-quality windows are neither evidence for nor against; they simply do not count
toward the N-of-M rule.

Tiers
-----
INFO      persistent shift that is mostly explained by heat / air-quality context
WATCH     persistent, unexplained deviation (or low-SpO2 guardrail)
ELEVATED  longer and/or stronger deviation
HIGH      long and strong deviation, or sustained very low SpO2
Tiers describe *how unusual and how persistent a pattern is*, never a diagnosis.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .config import Config
from .explain import explain_alert

TIER_ORDER = {"NONE": 0, "INFO": 1, "WATCH": 2, "ELEVATED": 3, "HIGH": 4}


def find_episodes(flag: np.ndarray, valid: np.ndarray, n: int, m: int, close_after: int,
                  max_gap_windows: int) -> List[Tuple[int, int, int]]:
    """N-of-M persistence with hysteresis.  Returns ``[(start_idx, end_idx, open_idx), ...]``."""
    episodes: List[Tuple[int, int, int]] = []
    recent: List[Tuple[int, bool]] = []  # (index, flagged) of the last M valid windows
    active = False
    start = open_idx = last_flag = -1
    unflag_run = 0
    gap = 0
    for i in range(len(flag)):
        if not valid[i]:
            gap += 1
            if active and gap > max_gap_windows:
                episodes.append((start, last_flag, open_idx))
                active = False
                recent = []
            continue
        gap = 0
        f = bool(flag[i])
        recent.append((i, f))
        if len(recent) > m:
            recent.pop(0)
        if not active:
            if f and sum(x for _, x in recent) >= n:
                active = True
                start = next(j for j, x in recent if x)
                open_idx, last_flag, unflag_run = i, i, 0
        else:
            if f:
                last_flag, unflag_run = i, 0
            else:
                unflag_run += 1
                if unflag_run >= close_after:
                    episodes.append((start, last_flag, open_idx))
                    active = False
                    recent = []
    if active:
        episodes.append((start, last_flag, open_idx))
    return episodes


def severity_tier(n_flagged: int, s_med: float, guard_n: int, min_spo2: float, cfg: Config) -> str:
    tier = "WATCH"
    if (n_flagged >= cfg.elevated_windows and s_med >= cfg.elevated_s) or \
       (n_flagged >= cfg.elevated_fast_windows and s_med >= cfg.elevated_s_fast):
        tier = "ELEVATED"
    if (n_flagged >= cfg.high_windows and s_med >= cfg.high_s) or \
       (n_flagged >= cfg.high_fast_windows and s_med >= cfg.high_s_fast):
        tier = "HIGH"
    if guard_n >= cfg.guard_min_windows and min_spo2 < cfg.spo2_guard_high:
        tier = "HIGH"
    return tier


def _confidence(seg: pd.DataFrame, flagged: pd.DataFrame, s_med: float, cfg: Config) -> Dict:
    """Heuristic (uncalibrated) confidence in [0,1] from data quality, baseline support and agreement."""
    data_quality = float(np.clip(seg["coverage"].mean(), 0, 1))
    support = float(np.clip(np.nanmedian(flagged["n_hr"]) / (3.0 * cfg.min_bucket_windows), 0, 1)) if len(flagged) else 0.0
    strength = float(1 - np.exp(-max(0.0, s_med - cfg.flag_threshold + 1.0) / 2.0))
    persistence = float(min(1.0, len(flagged) / 12.0))
    if "p_if" in flagged and flagged["p_if"].notna().any():
        agree = float((flagged["p_if"] >= cfg.iforest_gate).mean())
    else:
        agree = 0.5
    ctx = float(flagged["ctx_fraction"].mean()) if len(flagged) else 0.0
    factors = {
        "data_quality": data_quality,
        "baseline_support": support,
        "deviation_strength": strength,
        "persistence": persistence,
        "detector_agreement": 0.5 + 0.5 * agree,
        "context_certainty": 1.0 - 0.5 * ctx,
    }
    score = float(np.prod([max(v, 1e-3) for v in factors.values()]) ** (1.0 / len(factors)))
    label = "high" if score >= 0.7 else "medium" if score >= 0.45 else "low"
    return {"score": round(score, 3), "label": label, "factors": {k: round(v, 3) for k, v in factors.items()}}


def _episode_record(w: pd.DataFrame, s: int, e: int, o: int, kind: str, cfg: Config, uid: str) -> Dict:
    seg = w.iloc[s:e + 1]
    flag_col = "flag" if kind == "physiological_deviation" else "info_flag"
    flagged = seg[seg[flag_col]]
    flagged_open = w.iloc[s:o + 1]
    flagged_open = flagged_open[flagged_open[flag_col]]
    score_col = "S" if kind == "physiological_deviation" else "S_raw"
    s_med = float(flagged[score_col].median()) if len(flagged) else 0.0
    s_med_open = float(flagged_open[score_col].median()) if len(flagged_open) else 0.0
    guard = seg[seg["guard"]]
    min_spo2 = float(seg["spo2_mean"].min()) if seg["spo2_mean"].notna().any() else np.nan
    if kind == "physiological_deviation":
        tier = severity_tier(len(flagged), s_med, len(guard), min_spo2 if not np.isnan(min_spo2) else 100.0, cfg)
        tier_open = severity_tier(len(flagged_open), s_med_open,
                                  int(w.iloc[s:o + 1]["guard"].sum()), 100.0 if np.isnan(min_spo2) else min_spo2, cfg)
    else:
        tier = tier_open = "INFO"
    metrics = {}
    for m, unit in (("hr", "bpm"), ("lnhrv", "ms"), ("spo2", "%")):
        obs = flagged[{"hr": "hr_mean", "lnhrv": "lnhrv_mean", "spo2": "spo2_mean"}[m]].mean()
        exp_ = flagged[f"exp_{m}"].mean()
        ctx_ = flagged[f"ctx_{m}"].mean()
        if m == "lnhrv":
            obs, exp_, ctx_ = float(np.exp(obs)), float(np.exp(exp_)), float(np.exp(exp_ + ctx_) - np.exp(exp_))
        metrics[m] = {
            "unit": unit,
            "observed": None if np.isnan(obs) else round(float(obs), 2),
            "expected": None if np.isnan(exp_) else round(float(exp_), 2),
            "context_shift": None if np.isnan(ctx_) else round(float(ctx_), 2),
            "z_adj": round(float(flagged[f"a_{m}"].mean()), 2),
            "z_raw": round(float(flagged[f"araw_{m}"].mean()), 2),
        }
    env = {
        "ambient_temp": _r(seg["ambient_temp_mean"].mean()),
        "pm25": _r(seg["pm25_mean"].mean()),
        "aqi": _r(seg["aqi_mean"].mean()),
        "humidity": _r(seg["humidity_mean"].mean()),
    }
    rec = {
        "user_id": uid,
        "kind": kind,
        "tier": tier,
        "tier_at_open": tier_open,
        "start": seg["window_start"].iloc[0],
        "end": seg["window_end"].iloc[-1],
        "opened_at": w["window_end"].iloc[o],
        "duration_min": int((seg["window_end"].iloc[-1] - seg["window_start"].iloc[0]).total_seconds() // 60),
        "n_flagged": int(len(flagged)),
        "n_windows": int(len(seg)),
        "S_median": round(s_med, 2),
        "S_max": round(float(flagged[score_col].max()), 2) if len(flagged) else 0.0,
        "ctx_fraction": round(float(flagged["ctx_fraction"].mean()), 3) if len(flagged) else 0.0,
        "guardrail": bool(len(guard) >= cfg.guard_min_windows),
        "min_spo2": None if np.isnan(min_spo2) else round(min_spo2, 1),
        "metrics": metrics,
        "env": env,
        "state_mix": seg["state"].value_counts(normalize=True).round(2).to_dict(),
        "lat": _r(seg["lat_mean"].mean(), 5),
        "lon": _r(seg["lon_mean"].mean(), 5),
        "tile_id": seg["tile_id"].dropna().iloc[0] if "tile_id" in seg and seg["tile_id"].notna().any() else None,
    }
    rec["confidence"] = _confidence(seg, flagged, s_med, cfg)
    rec["explanation"] = explain_alert(rec, cfg)
    rec["alert_id"] = f"{uid}|{rec['start'].strftime('%Y%m%dT%H%M')}|{kind[:4]}"
    return rec


def _r(x, nd=2):
    return None if pd.isna(x) else round(float(x), nd)


def build_alerts(w: pd.DataFrame, cfg: Config) -> List[Dict]:
    """Build alert episodes for ONE user's scored window table (sorted by time)."""
    w = w.reset_index(drop=True)
    uid = str(w["user_id"].iloc[0]) if len(w) else "unknown"
    valid = w["valid"].to_numpy(bool)
    max_gap = max(1, cfg.max_gap_minutes // cfg.window_minutes)
    if cfg.use_persistence:
        n, m, close = cfg.persist_n, cfg.persist_m, cfg.close_after
    else:
        n, m, close = 1, 1, 1
    flag = (w["flag"] | w["guard"]).to_numpy(bool) & valid
    w["flag"] = flag
    eps = find_episodes(flag, valid, n, m, close, max_gap)
    out: List[Dict] = []
    covered = np.zeros(len(w), dtype=bool)
    for s, e, o in eps:
        out.append(_episode_record(w, s, e, o, "physiological_deviation", cfg, uid))
        covered[max(0, s - 2): e + 3] = True

    # context-associated shifts: raw deviation present, but explained by heat / air quality
    if cfg.use_context:
        w["info_flag"] = (w["S_raw"] >= cfg.flag_threshold) & ~w["flag"] & valid
        info_eps = find_episodes(w["info_flag"].to_numpy(bool), valid, n, m, close, max_gap)
        for s, e, o in info_eps:
            if covered[s:e + 1].any():
                continue
            seg = w.iloc[s:e + 1]
            if seg.loc[seg["info_flag"], "ctx_fraction"].mean() < 0.15:
                continue
            out.append(_episode_record(w, s, e, o, "context_associated_shift", cfg, uid))
    out.sort(key=lambda r: r["start"])
    return out
