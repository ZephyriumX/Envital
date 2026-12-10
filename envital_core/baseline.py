"""Personal baselines (robust, context-bucketed) and the environmental context model.

Baseline
--------
For each user we learn, per metric, a robust centre (median) and spread (scaled MAD) inside
context buckets ``(activity state, time-of-day band)``.  Sparse buckets fall back to the
state level, then to the user's global level; spreads are shrunk toward the state-level
spread so that small buckets do not produce over-confident z-scores.

Context model
-------------
Heat and pollution can legitimately shift heart rate, HRV and SpO2.  For each metric we fit a
*sign-constrained, ridge-to-prior, robust* regression of the baseline residual on the user's
exposure **relative to their usual exposure at that time of day**.  The fitted shift is
subtracted before scoring (``context-adjusted deviation``) and is also used to report how much
of a deviation is "explained" by the environment.  This is an association-based adjustment,
not a causal claim.
"""
from __future__ import annotations

import logging
from typing import Dict, Tuple

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

from .config import Config

logger = logging.getLogger(__name__)

# metric key -> (window column, adverse direction)
METRICS: Dict[str, Tuple[str, int]] = {
    "hr": ("hr_mean", +1),        # higher than usual is adverse
    "lnhrv": ("lnhrv_mean", -1),  # lower than usual is adverse
    "spo2": ("spo2_mean", -1),    # lower than usual is adverse
}
KEYS = ["state", "bucket_band"]


def _mad_sigma(x: pd.Series) -> float:
    x = x.dropna()
    if len(x) < 3:
        return np.nan
    return float(1.4826 * np.median(np.abs(x - np.median(x))))


class PersonalBaseline:
    """Robust per-user baseline.  ``fit`` on history; ``expected`` returns median / sigma / support."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.tables: Dict[str, Dict[str, pd.DataFrame]] = {}
        self.env_med: pd.DataFrame | None = None
        self.n_fit = 0

    # ------------------------------------------------------------------ fit
    def fit(self, hist: pd.DataFrame) -> "PersonalBaseline":
        h = hist[hist["valid"]]
        self.n_fit = len(h)
        for m, (col, _) in METRICS.items():
            floor = self.cfg.sigma_floor[m]
            k = self.cfg.mad_shrink_k
            hm = h.dropna(subset=[col])
            g_med = float(hm[col].median()) if len(hm) else np.nan
            g_sig = max(_mad_sigma(hm[col]) if len(hm) else np.nan, floor)
            # state level
            st = hm.groupby("state")[col].agg(med="median", n="count")
            st["sig"] = hm.groupby("state")[col].apply(_mad_sigma)
            st["sig"] = st["sig"].fillna(g_sig)
            st["sig"] = ((st["n"] * st["sig"] ** 2 + k * g_sig ** 2) / (st["n"] + k)) ** 0.5
            st["sig"] = st["sig"].clip(lower=floor)
            # bucket level
            bk = hm.groupby(KEYS)[col].agg(med="median", n="count")
            bk["sig"] = hm.groupby(KEYS)[col].apply(_mad_sigma)
            bk = bk[bk["n"] >= self.cfg.min_bucket_windows].copy()
            if len(bk):
                st_sig = st["sig"].reindex(bk.index.get_level_values(0)).to_numpy()
                bk["sig"] = bk["sig"].fillna(pd.Series(st_sig, index=bk.index))
                bk["sig"] = ((bk["n"] * bk["sig"] ** 2 + k * st_sig ** 2) / (bk["n"] + k)) ** 0.5
                bk["sig"] = bk["sig"].clip(lower=floor)
            self.tables[m] = {"bucket": bk, "state": st, "global": pd.Series({"med": g_med, "sig": g_sig, "n": len(hm)})}
        # usual environmental exposure per bucket (for *relative* exposure features)
        envs = h.groupby(KEYS)[["heat_excess", "pm_excess"]].median()
        env_state = h.groupby("state")[["heat_excess", "pm_excess"]].median()
        self.env_med = envs
        self.env_state = env_state
        return self

    # --------------------------------------------------------------- lookup
    def expected(self, w: pd.DataFrame) -> pd.DataFrame:
        """Median / sigma / support-n for every window (bucket -> state -> global fallback)."""
        out = pd.DataFrame(index=w.index)
        for m in METRICS:
            t = self.tables[m]
            key = pd.MultiIndex.from_frame(w[KEYS])
            bk = t["bucket"].reindex(key)
            st = t["state"].reindex(w["state"].values)
            med = pd.Series(bk["med"].to_numpy(), index=w.index)
            sig = pd.Series(bk["sig"].to_numpy(), index=w.index)
            n = pd.Series(bk["n"].to_numpy(), index=w.index)
            med = med.fillna(pd.Series(st["med"].to_numpy(), index=w.index))
            sig = sig.fillna(pd.Series(st["sig"].to_numpy(), index=w.index))
            n = n.fillna(pd.Series(st["n"].to_numpy(), index=w.index))
            med = med.fillna(t["global"]["med"])
            sig = sig.fillna(t["global"]["sig"])
            n = n.fillna(t["global"]["n"]).fillna(0)
            out[f"{m}_med"] = med
            out[f"{m}_sig"] = sig
            out[f"{m}_n"] = n
        return out

    def rel_exposure(self, w: pd.DataFrame) -> pd.DataFrame:
        """Exposure relative to what this user usually experiences in the same bucket."""
        key = pd.MultiIndex.from_frame(w[KEYS])
        b = self.env_med.reindex(key)
        b.index = w.index
        s = self.env_state.reindex(w["state"].values)
        s.index = w.index
        usual = b.fillna(s).fillna(0.0)
        return pd.DataFrame(
            {
                "heat_rel": (w["heat_excess"].fillna(0.0) - usual["heat_excess"]),
                "pm_rel": (w["pm_excess"].fillna(0.0) - usual["pm_excess"]),
            },
            index=w.index,
        )


class ContextModel:
    """Sign-constrained, prior-regularised, robust fit of environment -> baseline residual."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.coef: Dict[str, Dict[str, float]] = {m: dict(cfg.context_priors[m]) for m in METRICS}
        self.fitted: Dict[str, bool] = {m: False for m in METRICS}

    def fit(self, hist: pd.DataFrame, base: PersonalBaseline) -> "ContextModel":
        h = hist[hist["valid"] & hist["state"].isin(["sleep", "rest"])].copy()
        if len(h) < 100:
            return self
        exp = base.expected(h)
        rel = base.rel_exposure(h)
        for m, (col, direction) in METRICS.items():
            ok = h[col].notna()
            y = direction * (h.loc[ok, col] - exp.loc[ok, f"{m}_med"]) / exp.loc[ok, f"{m}_sig"]
            X = np.column_stack([rel.loc[ok, "heat_rel"], rel.loc[ok, "pm_rel"]])
            sig = exp.loc[ok, f"{m}_sig"].to_numpy()
            Xs = X / sig[:, None]  # work in sigma units
            if len(y) < 100 or np.std(X[:, 0]) + np.std(X[:, 1]) < 1e-6:
                continue
            pri = np.array([self.cfg.context_priors[m]["heat"], self.cfg.context_priors[m]["pm"]], dtype=float)
            mult = self.cfg.context_max_coef_mult
            upper = mult * pri + np.array([0.02, 0.0005]) * np.array([1, 1])
            # penalty scaled so the prior matters when exposure variation is small
            scale = np.maximum(np.abs(pri), 1e-3)
            lam = np.sqrt(self.cfg.context_ridge)
            yv = y.to_numpy()

            def resid(b):
                r1 = yv - Xs @ b
                r2 = lam * (b - pri) / scale * 0.1
                return np.concatenate([r1, r2])

            try:
                res = least_squares(resid, np.minimum(pri, upper), bounds=(np.zeros(2), upper), loss="soft_l1", f_scale=1.0)
                b = res.x
            except (ValueError, np.linalg.LinAlgError) as exc:
                logger.debug("context fit for %s failed, keeping prior: %s", m, exc)
                continue
            self.coef[m] = {"heat": float(b[0]), "pm": float(b[1])}
            self.fitted[m] = True
        return self

    def shift(self, w: pd.DataFrame, base: PersonalBaseline) -> pd.DataFrame:
        """Expected adverse shift (in the metric's native units, signed) attributable to context."""
        rel = base.rel_exposure(w)
        out = pd.DataFrame(index=w.index)
        for m, (_, direction) in METRICS.items():
            c = self.coef[m]
            adverse = c["heat"] * rel["heat_rel"] + c["pm"] * rel["pm_rel"]
            out[f"{m}_ctx"] = direction * adverse  # signed: +bpm for HR, -ln for HRV, -pp for SpO2
        return out
