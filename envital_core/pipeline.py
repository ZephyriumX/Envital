"""End-to-end Envital+ pipeline: raw events -> windows -> baselines -> scores -> alerts / recovery."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .alerts import TIER_ORDER, build_alerts
from .association import environment_association
from .baseline import ContextModel, PersonalBaseline
from .config import Config
from .detect import IFModel, flag_windows, score_windows
from .preprocess import make_windows
from .recovery import compute_recovery

try:
    import h3
except Exception:  # pragma: no cover
    h3 = None

SCORE_COLS = ["S", "S_raw", "ctx_fraction", "p_if"] + [
    f"{p}_{m}" for m in ("hr", "lnhrv", "spo2") for p in ("z", "zr", "a", "araw", "exp", "sig", "n", "ctx")
]


@dataclass
class PipelineResult:
    windows: pd.DataFrame
    alerts: pd.DataFrame
    recovery: pd.DataFrame
    association: Optional[Dict]
    config: Config
    baseline_summary: pd.DataFrame = field(default_factory=pd.DataFrame)


def _tile_ids(w: pd.DataFrame, res: int = 8) -> pd.Series:
    if h3 is None:
        return pd.Series([None] * len(w), index=w.index)
    out = []
    for la, lo in zip(w["lat_mean"].to_numpy(float), w["lon_mean"].to_numpy(float)):
        out.append(None if np.isnan(la) or np.isnan(lo) else h3.latlng_to_cell(la, lo, res))
    return pd.Series(out, index=w.index)


def score_user(w: pd.DataFrame, cfg: Config, seed: int = 0) -> pd.DataFrame:
    """Causal day-by-day scoring for one user (history only; no look-ahead)."""
    w = w.sort_values("window_start").reset_index(drop=True).copy()
    for c in SCORE_COLS:
        w[c] = np.nan
    w["flag"] = False
    w["guard"] = False
    w["phase"] = np.where(w["day_index"] < cfg.baseline_days, "calibration", "scoring")
    days = sorted(int(d) for d in w["day_index"].unique() if d >= cfg.baseline_days)
    flagged_prev = np.zeros(len(w), dtype=bool)   # any flag -> excluded from the baseline
    strong_prev = np.zeros(len(w), dtype=bool)    # strong flags -> excluded from the context fit
    for d in days:
        if cfg.adaptive_baseline:
            lo = max(0, d - cfg.baseline_window_days)
            hist_mask = (w["day_index"] >= lo) & (w["day_index"] < d)
            # keep flagged windows (and a 30-min buffer) out of the baseline -> no contamination
            buf = pd.Series(flagged_prev).rolling(13, center=True, min_periods=1).max().astype(bool).to_numpy()
            rng_mask = hist_mask.to_numpy()
            hist_mask = rng_mask & ~buf
            # The context model must be allowed to see context-driven shifts (those windows are often
            # flagged); only *strong* deviations are kept out so real events cannot be absorbed.
            sbuf = pd.Series(strong_prev).rolling(13, center=True, min_periods=1).max().astype(bool).to_numpy()
            ctx_mask = rng_mask & ~sbuf
        else:
            hist_mask = (w["day_index"] < cfg.baseline_days).to_numpy()
            ctx_mask = hist_mask
        hist = w[hist_mask]
        hist_ctx = w[ctx_mask]
        if hist["valid"].sum() < 150:
            continue
        base = PersonalBaseline(cfg).fit(hist)
        ctx = ContextModel(cfg).fit(hist_ctx, base) if cfg.use_context else None
        today = w["day_index"].to_numpy() == d
        wt = w[today]
        sc = score_windows(wt, base, ctx, cfg)
        if cfg.detector in ("iforest", "ensemble"):
            sc_h = score_windows(hist[hist["valid"]], base, ctx, cfg)
            ifm = IFModel(cfg, seed=seed).fit(sc_h)
            sc["p_if"] = ifm.percentile(sc)
        else:
            sc["p_if"] = np.nan
        valid = wt["valid"].to_numpy(bool)
        fl = flag_windows(sc, valid, cfg)["flag"].to_numpy(bool)
        guard = valid & (wt["spo2_mean"].to_numpy(float) < cfg.spo2_guard)
        # windows that are not valid carry no evidence
        for c in sc.columns:
            if c in w.columns:
                w.loc[today, c] = sc[c].to_numpy()
        w.loc[today & ~w["valid"].to_numpy(bool), ["S", "S_raw"]] = np.nan
        w.loc[today, "flag"] = fl
        w.loc[today, "guard"] = guard
        flagged_prev = (w["flag"] | w["guard"]).to_numpy(bool)
        strong_prev = ((w["S"] >= cfg.strong_threshold).fillna(False) | w["guard"]).to_numpy(bool)
    w["flag"] = w["flag"].astype(bool)
    w["guard"] = w["guard"].astype(bool)
    return w


def summarise_baselines(w: pd.DataFrame) -> pd.DataFrame:
    s = w[w["phase"] == "scoring"]
    return (
        s.groupby("user_id")
        .agg(
            windows=("valid", "size"),
            valid_pct=("valid", "mean"),
            flagged_pct=("flag", "mean"),
            median_S=("S", "median"),
            hr_expected=("exp_hr", "median"),
            hrv_expected_ms=("exp_lnhrv", lambda x: float(np.exp(np.nanmedian(x)))),
            spo2_expected=("exp_spo2", "median"),
        )
        .round(3)
        .reset_index()
    )


def run_pipeline(raw: pd.DataFrame, cfg: Optional[Config] = None, with_association: bool = True,
                 with_recovery: bool = True, seed: int = 0) -> PipelineResult:
    cfg = cfg or Config()
    raw = raw[[c for c in raw.columns if not c.startswith("gt_")]]  # the detector never sees truth
    windows = make_windows(raw, cfg)
    if windows.empty:
        return PipelineResult(windows, pd.DataFrame(), pd.DataFrame(), None, cfg)
    windows["tile_id"] = _tile_ids(windows)
    scored = [score_user(g, cfg, seed=seed) for _, g in windows.groupby("user_id", sort=False)]
    windows = pd.concat(scored, ignore_index=True)

    alerts: List[Dict] = []
    windows["alert_tier"] = "NONE"
    for uid, g in windows.groupby("user_id", sort=False):
        g = g.sort_values("window_start").reset_index(drop=True)
        eps = build_alerts(g[g["phase"] == "scoring"].reset_index(drop=True), cfg)
        alerts.extend(eps)
    alerts_df = pd.DataFrame(alerts)
    # label windows with the highest tier of any alert that covers them
    if not alerts_df.empty:
        rank = np.zeros(len(windows), dtype=int)
        for a in alerts:
            m = ((windows["user_id"] == a["user_id"]) & (windows["window_start"] >= a["start"]) & (windows["window_end"] <= a["end"])).to_numpy()
            rank[m] = np.maximum(rank[m], TIER_ORDER[a["tier"]])
        inv = {v: k for k, v in TIER_ORDER.items()}
        windows["alert_tier"] = [inv[r] for r in rank]
    recovery = compute_recovery(windows, cfg) if with_recovery else pd.DataFrame()
    assoc = environment_association(windows[windows["phase"] == "scoring"], cfg, seed=seed) if with_association else None
    return PipelineResult(windows, alerts_df, recovery, assoc, cfg, summarise_baselines(windows))
