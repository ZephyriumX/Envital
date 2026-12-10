"""Window-level scoring: robust personal z-scores (+ context adjustment) and Isolation Forest.

Terminology
-----------
* ``a_<m>``      adverse, context-adjusted robust z-score of metric *m* (0 when the deviation is
                 in the benign direction or the metric is missing -> missing means "no evidence").
* ``araw_<m>``   the same *without* the context adjustment.
* ``S`` / ``S_raw``  combined deviation score: sqrt(sum_m w_m * a_m^2).
* ``ctx_fraction``   share of the raw deviation explained by environmental context (0..1).
* ``p_if``       percentile of the window's Isolation-Forest score within the user's own history.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from .baseline import METRICS, ContextModel, PersonalBaseline
from .config import Config


def score_windows(w: pd.DataFrame, base: PersonalBaseline, ctx: Optional[ContextModel], cfg: Config) -> pd.DataFrame:
    """Return per-window deviation scores aligned with ``w.index``."""
    exp = base.expected(w)
    shift = ctx.shift(w, base) if (ctx is not None and cfg.use_context) else None
    out = pd.DataFrame(index=w.index)
    s2_adj = np.zeros(len(w))
    s2_raw = np.zeros(len(w))
    for m, (col, direction) in METRICS.items():
        x = w[col].to_numpy(float)
        med = exp[f"{m}_med"].to_numpy(float)
        sig = exp[f"{m}_sig"].to_numpy(float)
        z_raw = direction * (x - med) / sig
        z_adj = z_raw.copy()
        if shift is not None:
            z_adj = direction * (x - med - shift[f"{m}_ctx"].to_numpy(float)) / sig
        a_raw = np.nan_to_num(np.maximum(z_raw, 0.0), nan=0.0)
        a_adj = np.nan_to_num(np.maximum(z_adj, 0.0), nan=0.0)
        # do not let the context adjustment *create* extra deviation
        a_adj = np.minimum(a_adj, a_raw)
        wgt = cfg.metric_weights[m]
        s2_adj += wgt * a_adj ** 2
        s2_raw += wgt * a_raw ** 2
        out[f"z_{m}"] = z_adj
        out[f"zr_{m}"] = z_raw  # signed, adverse-positive, no context adjustment
        out[f"a_{m}"] = a_adj
        out[f"araw_{m}"] = a_raw
        out[f"exp_{m}"] = med
        out[f"sig_{m}"] = sig
        out[f"n_{m}"] = exp[f"{m}_n"].to_numpy(float)
        if shift is not None:
            out[f"ctx_{m}"] = shift[f"{m}_ctx"].to_numpy(float)
        else:
            out[f"ctx_{m}"] = 0.0
    out["S"] = np.sqrt(s2_adj)
    out["S_raw"] = np.sqrt(s2_raw)
    # share of the raw deviation that context explains (only meaningful when raw deviation is notable)
    with np.errstate(divide="ignore", invalid="ignore"):
        frac = np.where(out["S_raw"] > 1e-6, 1.0 - out["S"] / out["S_raw"], 0.0)
    out["ctx_fraction"] = np.clip(frac, 0.0, 1.0)
    return out


def _feat_matrix(sc: pd.DataFrame) -> np.ndarray:
    return sc[["a_hr", "a_lnhrv", "a_spo2"]].to_numpy(float)


class IFModel:
    """Isolation Forest over the adverse z-feature space, calibrated against the user's own history."""

    def __init__(self, cfg: Config, seed: int = 0):
        self.cfg = cfg
        self.seed = seed
        self.model: Optional[IsolationForest] = None
        self.hist_scores: Optional[np.ndarray] = None

    def fit(self, sc_hist: pd.DataFrame) -> "IFModel":
        X = _feat_matrix(sc_hist)
        if len(X) < 200:
            return self
        if len(X) > self.cfg.iforest_max_train:
            rng = np.random.default_rng(self.seed)
            X = X[rng.choice(len(X), self.cfg.iforest_max_train, replace=False)]
        self.model = IsolationForest(
            n_estimators=self.cfg.iforest_trees, contamination="auto", random_state=self.seed, n_jobs=1
        ).fit(X)
        self.hist_scores = np.sort(-self.model.score_samples(X))
        return self

    def percentile(self, sc: pd.DataFrame) -> np.ndarray:
        if self.model is None or self.hist_scores is None:
            return np.full(len(sc), np.nan)
        s = -self.model.score_samples(_feat_matrix(sc))
        return np.searchsorted(self.hist_scores, s, side="right") / float(len(self.hist_scores))


def flag_windows(sc: pd.DataFrame, valid: np.ndarray, cfg: Config) -> pd.DataFrame:
    """Apply the configured detector rule to scored windows -> boolean ``flag`` (+ guardrail)."""
    S = sc["S"].to_numpy(float)
    p_if = sc["p_if"].to_numpy(float) if "p_if" in sc else np.full(len(sc), np.nan)
    if cfg.detector == "stat":
        flag = S >= cfg.flag_threshold
    elif cfg.detector == "iforest":
        flag = np.nan_to_num(p_if, nan=0.0) >= cfg.iforest_flag_pct
        flag &= S >= 1.5  # IF alone is non-directional noise-prone; require some adverse deviation
    else:  # ensemble: stat rule, plus IF-supported joint deviations that are individually mild
        stat = S >= cfg.flag_threshold
        joint = (np.nan_to_num(p_if, nan=0.0) >= cfg.iforest_hi_pct) & (S >= cfg.iforest_low_s)
        flag = stat | joint
    return pd.DataFrame({"flag": flag & valid}, index=sc.index)
