"""Cleaning, resampling and windowing of raw wearable + environment events.

Design notes
------------
* Raw events may arrive at any rate (the original simulator emitted one every 5 s); we first
  bring every user onto a regular 1-minute grid so that *gaps become visible* instead of being
  silently skipped.
* Physiologically impossible values are masked; isolated outliers are removed with a Hampel
  filter (robust, local, keeps genuine sustained shifts).  Missing data is never invented for
  physiology; environment values may be forward-filled for up to 30 minutes.
* Windows carry a ``coverage`` score.  Low-coverage windows are kept but marked invalid so
  that the persistence layer can reason about missing data explicitly.
"""
from __future__ import annotations

from typing import Dict, Iterable

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from .config import Config

RAW_ALIASES = {
    "heart_rate": "hr", "bpm": "hr", "hr_bpm": "hr",
    "rmssd": "hrv", "hrv_rmssd": "hrv", "hrv_ms": "hrv",
    "spo2_pct": "spo2", "oxygen": "spo2", "blood_oxygen": "spo2",
    "step_count": "steps", "latitude": "lat", "longitude": "lon", "lng": "lon",
    "temp": "ambient_temp", "temperature": "ambient_temp", "pm2_5": "pm25", "pm2.5": "pm25",
    "ts": "timestamp", "time": "timestamp", "datetime": "timestamp", "user": "user_id",
    "noise_db": "noise",
}
NUMERIC = ["hr", "hrv", "spo2", "steps", "sleep", "lat", "lon", "ambient_temp", "humidity", "pm25", "pm10", "aqi"]
ENV_COLS = ["ambient_temp", "humidity", "pm25", "pm10", "aqi"]


def heat_index_c(t_c, rh):
    """NWS Rothfusz heat index (returns deg C; equals air temperature below ~27 C / 40% RH)."""
    t = np.asarray(t_c, dtype=float) * 9 / 5 + 32
    r = np.asarray(rh, dtype=float)
    hi = (-42.379 + 2.04901523 * t + 10.14333127 * r - 0.22475541 * t * r - 6.83783e-3 * t ** 2
          - 5.481717e-2 * r ** 2 + 1.22874e-3 * t ** 2 * r + 8.5282e-4 * t * r ** 2 - 1.99e-6 * t ** 2 * r ** 2)
    hi = np.where(t < 80, t, hi)
    hi_c = (hi - 32) * 5 / 9
    return np.clip(hi_c, np.asarray(t_c, dtype=float), np.asarray(t_c, dtype=float) + 15.0)


# ------------------------------------------------------------------------- normalisation
def normalise_raw(df: pd.DataFrame) -> pd.DataFrame:
    """Rename aliases, coerce types, UTC timestamps, drop duplicates; keep only known columns."""
    df = df.rename(columns={c: RAW_ALIASES.get(c.lower(), c.lower()) for c in df.columns}).copy()
    if "timestamp" not in df or "user_id" not in df:
        raise ValueError("raw data needs at least 'timestamp' and 'user_id' columns")
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    df = df.dropna(subset=["timestamp"])
    df["user_id"] = df["user_id"].astype(str)
    for c in NUMERIC:
        if c not in df:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.sort_values(["user_id", "timestamp"]).drop_duplicates(["user_id", "timestamp"], keep="last")
    return df[["timestamp", "user_id"] + NUMERIC].reset_index(drop=True)


def mask_impossible(df: pd.DataFrame) -> pd.DataFrame:
    """Set physiologically impossible readings to NaN (counted, never silently 'fixed')."""
    df = df.copy()
    df.loc[~df["hr"].between(30, 230), "hr"] = np.nan
    df.loc[~df["spo2"].between(60, 100), "spo2"] = np.nan
    df.loc[~(df["hrv"] > 0) | (df["hrv"] > 300), "hrv"] = np.nan
    df.loc[~df["steps"].between(0, 300), "steps"] = np.nan
    df.loc[~df["lat"].between(-90, 90), ["lat", "lon"]] = np.nan
    df.loc[~df["lon"].between(-180, 180), ["lat", "lon"]] = np.nan
    return df


# ------------------------------------------------------------------------- hampel filter
def hampel_mask(x: np.ndarray, window: int, k: float, floor: float) -> np.ndarray:
    """True where a sample is an outlier w.r.t. its centred rolling median (NaN-safe)."""
    n = len(x)
    if n == 0:
        return np.zeros(0, dtype=bool)
    half = window // 2
    pad = np.pad(x.astype(float), (half, half), constant_values=np.nan)
    win = sliding_window_view(pad, window)
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            med = np.nanmedian(win, axis=1)
            mad = np.nanmedian(np.abs(win - med[:, None]), axis=1)
    thr = np.maximum(k * 1.4826 * np.nan_to_num(mad), floor)
    out = np.abs(x - med) > thr
    out &= ~np.isnan(x) & ~np.isnan(med)
    return out


# ------------------------------------------------------------------------- 1-minute grid
def to_minute_grid(df: pd.DataFrame) -> pd.DataFrame:
    """Per user, aggregate to a regular 1-minute grid (gaps stay NaN)."""
    out = []
    agg = {c: "mean" for c in ["hr", "hrv", "spo2", "lat", "lon"] + ENV_COLS}
    agg["steps"] = "sum"
    agg["sleep"] = "max"
    for uid, g in df.groupby("user_id", sort=False):
        g = g.set_index("timestamp")
        r = g.resample("1min")
        m = r.agg(agg)
        # steps: sum() returns 0 for empty minutes -> restore NaN where no data at all
        cnt = r["hr"].count() + r["steps"].count() + r["spo2"].count() + r["hrv"].count()
        m.loc[cnt == 0, ["steps", "sleep"]] = np.nan
        m.loc[(r["steps"].count() == 0), "steps"] = np.nan
        m["user_id"] = uid
        out.append(m.reset_index())
    return pd.concat(out, ignore_index=True) if out else df.iloc[0:0]


def remove_outliers(g: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """Hampel-filter HR / ln(HRV) / SpO2 of one user's minute grid; records how many were removed."""
    g = g.copy()
    g["lnhrv"] = np.log(g["hrv"])
    flags = np.zeros(len(g), dtype=int)
    for col, key in (("hr", "hr"), ("lnhrv", "lnhrv"), ("spo2", "spo2")):
        m = hampel_mask(g[col].to_numpy(float), cfg.hampel_window, cfg.hampel_k, cfg.hampel_floor[key])
        flags += m.astype(int)
        g.loc[m, col] = np.nan
    g["hrv"] = np.exp(g["lnhrv"])
    g["n_outliers"] = flags
    return g


# ------------------------------------------------------------------------- windows
def make_windows(raw: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """Raw events -> per-user tumbling windows with quality flags.  Returns one row per window."""
    df = mask_impossible(normalise_raw(raw))
    grid = to_minute_grid(df)
    rows = []
    wm = cfg.window_minutes
    for uid, g in grid.groupby("user_id", sort=False):
        g = remove_outliers(g.sort_values("timestamp"), cfg).set_index("timestamp")
        # environment: forward-fill short gaps only (phone / station feed hiccups)
        g[ENV_COLS] = g[ENV_COLS].ffill(limit=30)
        g[["lat", "lon"]] = g[["lat", "lon"]].ffill(limit=60)
        r = g.resample(f"{wm}min", label="left", closed="left")
        w = pd.DataFrame(
            {
                "hr_mean": r["hr"].mean(),
                "hr_std": r["hr"].std(),
                "hr_n": r["hr"].count(),
                "lnhrv_mean": r["lnhrv"].mean(),
                "spo2_mean": r["spo2"].mean(),
                "spo2_min": r["spo2"].min(),
                "spo2_n": r["spo2"].count(),
                "steps_sum": r["steps"].sum(min_count=1),
                "sleep_frac": r["sleep"].mean(),
                "lat_mean": r["lat"].mean(),
                "lon_mean": r["lon"].mean(),
                "ambient_temp_mean": r["ambient_temp"].mean(),
                "humidity_mean": r["humidity"].mean(),
                "pm25_mean": r["pm25"].mean(),
                "pm10_mean": r["pm10"].mean(),
                "aqi_mean": r["aqi"].mean(),
                "n_outliers": r["n_outliers"].sum(),
            }
        )
        w["hrv_mean"] = np.exp(w["lnhrv_mean"])
        w["coverage"] = w["hr_n"] / float(wm)
        w["valid"] = (w["coverage"] >= cfg.min_window_coverage) & w["hr_mean"].notna()
        w["user_id"] = uid
        rows.append(w.reset_index().rename(columns={"timestamp": "window_start"}))
    out = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    if out.empty:
        return out
    out["window_end"] = out["window_start"] + pd.Timedelta(minutes=wm)
    return add_context_features(out, cfg)


def add_context_features(w: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """Local time, activity state, environmental load features."""
    w = w.sort_values(["user_id", "window_start"]).reset_index(drop=True)
    local = w["window_start"].dt.tz_convert(cfg.tz)
    w["local_hour"] = local.dt.hour + local.dt.minute / 60.0
    w["band"] = (local.dt.hour // cfg.time_band_hours).astype(int)
    w["local_date"] = local.dt.date.astype(str)
    first = w.groupby("user_id")["window_start"].transform("min").dt.tz_convert(cfg.tz).dt.normalize()
    w["day_index"] = ((local.dt.normalize() - first).dt.days).astype(int)

    steps = w["steps_sum"].fillna(0.0)
    vig = (steps >= cfg.steps_vigorous).astype(int)
    recent_vig = (
        vig.groupby(w["user_id"]).transform(lambda s: s.rolling(cfg.recovery_windows + 1, min_periods=1).max())
    )
    state = np.where(
        w["sleep_frac"].fillna(0) >= 0.5, "sleep",
        np.where(vig == 1, "vigorous",
                 np.where(recent_vig == 1, "recovery",
                          np.where(steps >= cfg.steps_light, "light", "rest"))),
    )
    w["state"] = state
    # time bands only meaningful for sleep/rest; other states pooled
    w["bucket_band"] = np.where(np.isin(w["state"], ["sleep", "rest"]), w["band"], -1)

    w["heat_index_mean"] = heat_index_c(w["ambient_temp_mean"], w["humidity_mean"])
    w["heat_excess"] = np.maximum(0.0, w["ambient_temp_mean"] - cfg.heat_threshold_c)
    w["pm_excess"] = np.maximum(0.0, w["pm25_mean"] - cfg.pm25_threshold)
    return w
