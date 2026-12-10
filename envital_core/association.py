"""Exposure-association analysis: do physiological deviations track heat / air quality?

This module reports **associations**, never causes.  Safeguards built in:
  * deviations are measured against the user's *own* time-of-day / activity baseline, so the
    ordinary daily rhythm is already removed;
  * exposure is expressed *relative to the user's usual exposure at that time of day*
    (removes the shared diurnal cycle of temperature and traffic pollution);
  * only sleep / rest windows are used (activity is the dominant confounder otherwise);
  * uncertainty comes from a block bootstrap over (user, day) groups; an association is only
    called "reliable" when the 95% interval excludes zero;
  * lags are explored but reported as exploratory.
Unmeasured confounders (indoor vs outdoor, sleep debt, illness, caffeine, ...) remain.
"""
from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from .config import Config

ENV_VARS = {"ambient_temp_mean": "Temperature (°C)", "pm25_mean": "PM2.5 (µg/m³)"}
METRIC_LABEL = {"hr": "Heart rate", "lnhrv": "HRV", "spo2": "SpO₂"}


def _prep(w: pd.DataFrame, cfg: Config, lag_windows: int) -> pd.DataFrame:
    d = w[w["valid"] & w["state"].isin(["sleep", "rest"]) & w["S"].notna()].copy()
    d["date"] = d["local_date"]
    return d


def _rel_env(w_all: pd.DataFrame, col: str, lag_windows: int) -> pd.Series:
    """Exposure minus the user's median exposure in the same time band, optionally lagged."""
    s = w_all.groupby("user_id")[col].shift(lag_windows) if lag_windows else w_all[col]
    med = s.groupby([w_all["user_id"], w_all["band"]]).transform("median")
    return s - med


def _boot(x: np.ndarray, y: np.ndarray, groups: np.ndarray, B: int, rng: np.random.Generator):
    """Spearman rho and Q4-Q1 median difference with a block bootstrap over groups."""
    rx, ry = rankdata(x), rankdata(y)
    uniq, inv = np.unique(groups, return_inverse=True)
    idx = [np.where(inv == g)[0] for g in range(len(uniq))]

    def stats(sel):
        a, b, xs, ys = rx[sel], ry[sel], x[sel], y[sel]
        rho = np.corrcoef(a, b)[0, 1] if len(sel) > 5 else np.nan
        q1, q3 = np.nanpercentile(xs, [25, 75])
        lo, hi = ys[xs <= q1], ys[xs >= q3]
        diff = (np.median(hi) - np.median(lo)) if len(lo) and len(hi) else np.nan
        return rho, diff

    rho0, diff0 = stats(np.arange(len(x)))
    rhos, diffs = [], []
    for _ in range(B):
        pick = rng.integers(0, len(idx), len(idx))
        sel = np.concatenate([idx[i] for i in pick])
        r, d_ = stats(sel)
        rhos.append(r); diffs.append(d_)
    ci = lambda v: (float(np.nanpercentile(v, 2.5)), float(np.nanpercentile(v, 97.5)))
    return rho0, ci(rhos), diff0, ci(diffs)


def environment_association(w: pd.DataFrame, cfg: Config, lags_minutes=(0, 60, 180), B: int = 150, seed: int = 0) -> Dict:
    """Return ``{"table": DataFrame, "notes": [...], "caveat": str}`` for scored windows ``w``."""
    rng = np.random.default_rng(seed)
    w = w.sort_values(["user_id", "window_start"]).reset_index(drop=True)
    rows: List[Dict] = []
    for lag_m in lags_minutes:
        lag_w = lag_m // cfg.window_minutes
        for env, env_label in ENV_VARS.items():
            rel = _rel_env(w, env, lag_w)
            tmp = w.assign(_rel=rel)
            d = _prep(tmp, cfg, lag_w)
            d = d[d["_rel"].notna()]
            for m, label in METRIC_LABEL.items():
                col = f"zr_{m}"
                dd = d[d[col].notna()]
                if len(dd) < 200:
                    continue
                x = dd["_rel"].to_numpy(float)
                if np.ptp(x) < 1e-6:
                    continue
                y = dd[col].to_numpy(float)
                g = (dd["user_id"] + "|" + dd["date"]).to_numpy()
                rho, rho_ci, diff, diff_ci = _boot(x, y, g, B, rng)
                reliable = (rho_ci[0] > 0) or (rho_ci[1] < 0)
                rows.append(
                    {
                        "environment": env_label, "metric": label, "lag_min": lag_m, "n_windows": int(len(dd)),
                        "spearman_rho": round(float(rho), 3), "rho_ci_lo": round(rho_ci[0], 3), "rho_ci_hi": round(rho_ci[1], 3),
                        "q4_minus_q1_sd": round(float(diff), 3), "diff_ci_lo": round(diff_ci[0], 3), "diff_ci_hi": round(diff_ci[1], 3),
                        "reliable": bool(reliable),
                        "reading": (
                            "no reliable association" if not reliable else
                            "higher exposure goes with more adverse readings" if rho > 0 else
                            "higher exposure goes with more favourable readings"
                        ),
                    }
                )
    table = pd.DataFrame(rows)
    notes = [
        "Positive rho / Q4-Q1 = readings move in the adverse direction (HR up, HRV down, SpO₂ down) as exposure rises.",
        "Deviations are relative to each user's own baseline; exposure is relative to the user's usual exposure at that time of day.",
        "Lagged results (60/180 min) are exploratory.",
    ]
    return {
        "table": table,
        "notes": notes,
        "caveat": "Associations only. Not causal: indoor/outdoor exposure, sleep debt, illness and other confounders are not measured.",
    }
