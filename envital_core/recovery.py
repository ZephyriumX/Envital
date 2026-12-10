"""Personalised, explainable nightly recovery score (0-100, 50 = typical *for this person*).

Components (all compared with the user's own recent nights, never with a population norm):
  * sleep HRV (ln RMSSD)      weight 0.40  higher than usual is favourable
  * sleeping heart rate       weight 0.30  lower than usual is favourable
  * sleep duration            weight 0.20  longer than usual is favourable (capped at +1 SD)
  * sleeping SpO2             weight 0.10  higher than usual is favourable
The weighted favourable z-score Z is mapped with the normal CDF: ``score = 100 * Phi(Z / 0.55)``.
Weights are transparent engineering choices (see docs/RECOVERY.md), not clinically validated.
"""
from __future__ import annotations

from math import erf, sqrt
from typing import Dict, List

import numpy as np
import pandas as pd

from .config import Config

WEIGHTS = {"hrv": 0.40, "rhr": 0.30, "sleep": 0.20, "spo2": 0.10}
SCALE = float(np.sqrt(sum(w ** 2 for w in WEIGHTS.values())))
# prior spreads used to stabilise the user's own spread when few nights exist
PRIOR_SD = {"hrv": 0.15, "rhr": 3.0, "sleep": 45.0, "spo2": 0.7}
SIGN = {"hrv": +1, "rhr": -1, "sleep": +1, "spo2": +1}
LABELS = {"hrv": "Sleep HRV", "rhr": "Sleeping heart rate", "sleep": "Sleep duration", "spo2": "Sleeping SpO₂"}


def _phi(x: float) -> float:
    return 0.5 * (1.0 + erf(x / sqrt(2.0)))


def nightly_features(w: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """One row per user-night with raw sleep features."""
    s = w[w["state"] == "sleep"].copy()
    if s.empty:
        return pd.DataFrame()
    local = s["window_start"].dt.tz_convert(cfg.tz)
    s["night_of"] = (local - pd.Timedelta(hours=12)).dt.date
    rows = []
    for (uid, night), g in s.groupby(["user_id", "night_of"]):
        v = g[g["valid"]]
        if len(v) < 24:  # < 2 hours of valid sleep data
            rows.append({"user_id": uid, "night_of": night, "status": "insufficient_data", "sleep": float(len(g) * cfg.window_minutes)})
            continue
        hr = np.sort(v["hr_mean"].dropna().to_numpy())
        k = max(3, int(0.3 * len(hr)))
        rows.append(
            {
                "user_id": uid, "night_of": night, "status": "ok",
                "sleep": float(len(g) * cfg.window_minutes),
                "rhr": float(hr[:k].mean()),
                "hrv": float(v["lnhrv_mean"].median()),
                "spo2": float(v["spo2_mean"].median()) if v["spo2_mean"].notna().any() else np.nan,
                "env_temp": float(g["ambient_temp_mean"].mean()),
                "env_pm25": float(g["pm25_mean"].mean()),
            }
        )
    return pd.DataFrame(rows)


def compute_recovery(w: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    feats = nightly_features(w, cfg)
    if feats.empty:
        return pd.DataFrame()
    out: List[Dict] = []
    for uid, g in feats.sort_values("night_of").groupby("user_id"):
        g = g.reset_index(drop=True)
        for i, r in g.iterrows():
            rec = {"user_id": uid, "night_of": r["night_of"], "wake_date": r["night_of"] + pd.Timedelta(days=1),
                   "status": r["status"], "score": None, "label": None, "components": {}, "drivers": [], "env_note": None}
            if r["status"] != "ok":
                out.append(rec); continue
            prior = g.iloc[max(0, i - cfg.recovery_history_nights): i]
            prior = prior[prior["status"] == "ok"]
            if len(prior) < cfg.recovery_min_nights:
                rec["status"] = "calibrating"
                out.append(rec); continue
            comps, Z = {}, 0.0
            for key in WEIGHTS:
                hist = prior[key].dropna().to_numpy(float)
                if len(hist) < cfg.recovery_min_nights or np.isnan(r[key]):
                    comps[key] = None
                    continue
                med = float(np.median(hist))
                sd_n = float(1.4826 * np.median(np.abs(hist - med))) if len(hist) > 2 else PRIOR_SD[key]
                k = 6.0
                sd = float(np.sqrt((len(hist) * sd_n ** 2 + k * PRIOR_SD[key] ** 2) / (len(hist) + k)))
                sd = max(sd, 0.7 * PRIOR_SD[key])
                z = SIGN[key] * (float(r[key]) - med) / sd
                z = float(np.clip(z, -3, 1.0 if key == "sleep" else 3))
                comps[key] = {"value": round(float(np.exp(r[key])) if key == "hrv" else float(r[key]), 2),
                              "usual": round(float(np.exp(med)) if key == "hrv" else med, 2),
                              "z_favourable": round(z, 2), "weight": WEIGHTS[key]}
                Z += WEIGHTS[key] * z
            used = {k_: v for k_, v in comps.items() if v is not None}
            if not used:
                rec["status"] = "insufficient_data"; out.append(rec); continue
            wsum = sum(v["weight"] for v in used.values())
            Z = Z / wsum  # re-normalise if a component is missing
            score = 100.0 * _phi(Z / SCALE)
            rec.update(score=round(score, 1), components=comps,
                       label="below your usual" if score < 35 else "above your usual" if score > 65 else "about your usual")
            ranked = sorted(used.items(), key=lambda kv: kv[1]["z_favourable"] * kv[1]["weight"])
            rec["drivers"] = [
                f"{LABELS[k_]} {'lower' if v['value'] < v['usual'] else 'higher'} than usual "
                f"({v['value']:g} vs {v['usual']:g})"
                for k_, v in ranked[:2] if abs(v["z_favourable"]) >= 0.5
            ]
            notes = []
            if r["env_temp"] >= cfg.heat_threshold_c:
                notes.append(f"warm night (~{r['env_temp']:.0f}°C)")
            if r["env_pm25"] >= cfg.pm25_threshold:
                notes.append(f"elevated PM2.5 (~{r['env_pm25']:.0f} µg/m³)")
            if notes:
                rec["env_note"] = "Context: " + ", ".join(notes) + ". Association only; not adjusted for."
            out.append(rec)
    return pd.DataFrame(out)
