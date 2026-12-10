"""Labeled wearable + environment simulator.

Why synthetic?  Public wearable datasets do not give us what this project needs in one
place: multi-week per-person streams (for personal baselines and persistence) *with*
location-matched air quality / heat *and* known ground truth for evaluation.  This
simulator produces exactly that, with explicit ground-truth labels for:

* ``gt_event``        sustained physiological deviations (what we want to alert on)
* ``gt_artifact``     short sensor glitches (what we must NOT alert on)
* ``gt_ctx_episode``  heat / smog periods (physiology shifts here are context-driven)
* ``gt_activity``     the true activity state (workouts must not trigger alerts)

IMPORTANT: every number produced by evaluating on this data describes behaviour under
*this generator's assumptions*.  It is a controlled test-bench, not evidence of clinical
performance.  The parameters are chosen to be physiologically plausible (see docs/DATA.md).
"""
from __future__ import annotations

import argparse
import os
import json
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.signal import lfilter

try:  # h3 is optional for the simulator (only used for a spatial pollution factor)
    import h3
except Exception:  # pragma: no cover
    h3 = None

CITY_LAT, CITY_LON = 28.6139, 77.2090  # Delhi-ish, matches the original project demo
EVENT_TYPES = ["resting_tachycardia", "low_spo2_episode", "autonomic_stress", "illness_like_drift"]


# --------------------------------------------------------------------------- helpers
def aqi_from_pm25(pm: np.ndarray) -> np.ndarray:
    """US-EPA-style piecewise-linear PM2.5 -> AQI (approximation of the breakpoint table)."""
    xs = [0, 12.0, 35.4, 55.4, 150.4, 250.4, 350.4, 500.4]
    ys = [0, 50, 100, 150, 200, 300, 400, 500]
    return np.interp(np.clip(pm, 0, 500.4), xs, ys)


def _ar1(n: int, phi: float, sigma: float, rng: np.random.Generator) -> np.ndarray:
    """Stationary AR(1) noise with marginal std ``sigma``."""
    e = rng.standard_normal(n) * sigma * np.sqrt(1 - phi ** 2)
    return lfilter([1.0], [1.0, -phi], e)


def _lowpass(x: np.ndarray, tau_min: float) -> np.ndarray:
    a = 1.0 / max(tau_min, 1.0)
    return lfilter([a], [1.0, -(1 - a)], x)


def _trapezoid(n: int, start: int, dur: int, ramp: int = 10) -> np.ndarray:
    """0..1 envelope with linear ramps, defined on [start, start+dur)."""
    out = np.zeros(n)
    end = min(n, start + dur)
    if start >= n or end <= start:
        return out
    idx = np.arange(start, end)
    up = np.clip((idx - start + 1) / ramp, 0, 1)
    down = np.clip((end - idx) / ramp, 0, 1)
    out[start:end] = np.minimum(up, down)
    return out


def _cell_factor(lat: float, lon: float, lo: float = 0.75, hi: float = 1.45) -> float:
    """Deterministic pseudo-random pollution multiplier per H3 cell (spatial heterogeneity)."""
    if h3 is None:  # pragma: no cover
        return 1.0
    cell = h3.latlng_to_cell(lat, lon, 7)
    h = (int(cell, 16) * 2654435761) % 10007
    return lo + (hi - lo) * (h / 10007.0)


# --------------------------------------------------------------------------- profiles
@dataclass
class UserProfile:
    user_id: str
    rhr_awake: float          # resting HR while awake & sedentary (bpm)
    sleep_drop: float         # how far HR dips during sleep (bpm)
    hrv_base: float           # awake RMSSD (ms)
    spo2_base: float
    chrono_shift_h: float
    fitness: float            # scales exercise HR response
    heat_sens: float          # multiplier on heat effect
    pm_sens: float            # multiplier on pollution effect
    home_lat: float
    home_lon: float
    work_lat: float
    work_lon: float
    works_weekdays: bool = True


def make_profile(i: int, rng: np.random.Generator) -> UserProfile:
    home_lat = 28.50 + rng.uniform(0.02, 0.18)
    home_lon = 77.05 + rng.uniform(0.02, 0.20)
    return UserProfile(
        user_id=f"user_{i + 1}",
        rhr_awake=float(rng.uniform(60, 76)),
        sleep_drop=float(rng.uniform(7, 12)),
        hrv_base=float(rng.uniform(32, 70)),
        spo2_base=float(rng.uniform(96.3, 98.3)),
        chrono_shift_h=float(rng.normal(0, 0.5)),
        fitness=float(rng.uniform(0.75, 1.15)),
        heat_sens=float(rng.uniform(0.5, 1.5)),
        pm_sens=float(rng.uniform(0.5, 1.5)),
        home_lat=home_lat,
        home_lon=home_lon,
        work_lat=home_lat + float(rng.normal(0, 0.025)),
        work_lon=home_lon + float(rng.normal(0, 0.025)),
        works_weekdays=bool(rng.random() < 0.85),
    )


# --------------------------------------------------------------------------- city environment
def make_city_env(n_min: int, start_local_hour: float, days: int, rng: np.random.Generator) -> pd.DataFrame:
    """Minute-resolution city-level temperature / humidity / PM2.5 with heat-wave and smog episodes."""
    n_h = days * 24 + 2
    hour_idx = np.arange(n_h)
    local_h = (start_local_hour + hour_idx) % 24
    day_i = (start_local_hour + hour_idx) // 24

    day_base = 26.5 + np.convolve(rng.normal(0, 1.8, days + 3), np.ones(2) / 2, mode="same")
    temp = day_base[day_i.astype(int)] + 6.0 * np.sin(2 * np.pi * (local_h - 9.0) / 24.0) + rng.normal(0, 0.4, n_h)
    # 1-2 heat-wave episodes (2 days, +4..+7 C)
    for _ in range(int(rng.integers(1, 3))):
        d0 = int(rng.integers(max(1, days // 3), max(2, days - 2)))
        sel = (day_i >= d0) & (day_i < d0 + 2)
        temp[sel] += rng.uniform(4.0, 7.0)
    hum = np.clip(78 - 1.7 * (temp - 25) + rng.normal(0, 3, n_h), 20, 95)

    rush = np.exp(-0.5 * ((local_h - 8.5) / 1.3) ** 2) + np.exp(-0.5 * ((local_h - 19.5) / 1.6) ** 2)
    night = np.exp(-0.5 * ((((local_h + 12) % 24) - 12 - 2) / 3.0) ** 2) * 0.6  # night-time inversion bump
    pm = 30 + 28 * rush + 14 * night + rng.normal(0, 4, n_h)
    # smog episodes (1-2 days, +70..+170 ug/m3)
    for _ in range(int(rng.integers(1, 3))):
        d0 = int(rng.integers(max(1, days // 4), max(2, days - 1)))
        sel = (day_i >= d0) & (day_i < d0 + int(rng.integers(1, 3)))
        pm[sel] += rng.uniform(70, 170)
    pm = np.clip(pm * np.exp(rng.normal(0, 0.06, n_h)), 5, 480)

    t_h = np.arange(n_h) * 60.0
    t_m = np.arange(n_min)
    out = pd.DataFrame(
        {
            "temp": np.interp(t_m, t_h, temp),
            "hum": np.interp(t_m, t_h, hum),
            "pm25": np.interp(t_m, t_h, pm),
        }
    )
    return out


# --------------------------------------------------------------------------- one user
def _schedule(days: int, start_local_hour: float, p: UserProfile, rng: np.random.Generator, start_weekday: int):
    """Return (sleep bool[n], intensity float[n], at_work float[n]) at 1-minute resolution."""
    n = days * 1440
    sleep = np.zeros(n, dtype=bool)
    inten = np.zeros(n)
    at_work = np.zeros(n)
    off = int(round(-start_local_hour * 60))  # minute index of local midnight of day 0 (<=0)

    def mark(arr, a, b, val):
        a = max(0, int(a)); b = min(n, int(b))
        if b > a:
            arr[a:b] = val

    for d in range(-1, days + 1):
        day0 = off + d * 1440
        weekday = (start_weekday + d) % 7
        # sleep
        onset = float(np.clip(rng.normal(23.0 + p.chrono_shift_h, 0.7), 21.5, 25.5)) * 60
        dur = float(np.clip(rng.normal(7.2, 0.8), 5.0, 9.0)) * 60
        mark(sleep, day0 + onset, day0 + onset + dur, True)
        wake = day0 + onset + dur
        # commute / work
        if p.works_weekdays and weekday < 5:
            c1 = day0 + rng.normal(8.5, 0.4) * 60
            cdur = rng.integers(25, 46)
            c2 = day0 + rng.normal(18.0, 0.6) * 60
            mark(inten, c1, c1 + cdur, rng.uniform(0.25, 0.38))
            mark(inten, c2, c2 + cdur, rng.uniform(0.25, 0.38))
            mark(at_work, c1 + cdur, c2, 1.0)
        # light walking bouts
        for _ in range(int(rng.integers(5, 11))):
            s = day0 + rng.uniform(7.5, 21.5) * 60
            mark(inten, s, s + rng.integers(4, 15), rng.uniform(0.2, 0.35))
        # workout
        if rng.random() < 0.5:
            s = day0 + (rng.uniform(6.0, 7.8) if rng.random() < 0.5 else rng.uniform(17.0, 20.0)) * 60
            mark(inten, s, s + rng.integers(25, 61), rng.uniform(0.62, 0.9))
    inten[sleep] = 0.0
    return sleep, inten, np.clip(_lowpass(at_work, 3), 0, 1)


def _place_events(n: int, days: int, baseline_days: int, intensity: np.ndarray, env: pd.DataFrame,
                  rng: np.random.Generator) -> List[Dict]:
    """Randomly place non-overlapping sustained events after the calibration period."""
    events: List[Dict] = []
    lo = baseline_days * 1440 + 360
    hi = n - 200
    if hi <= lo:
        return events
    n_events = int(rng.poisson(0.4 * (days - baseline_days)))
    n_events = max(n_events, 3 if days - baseline_days >= 6 else 1)
    probs = np.array([0.28, 0.28, 0.28, 0.16])
    hot = (env["temp"].values > 33) | (env["pm25"].values > 130)
    tries = 0
    while len(events) < n_events and tries < 400:
        tries += 1
        et = str(rng.choice(EVENT_TYPES, p=probs))
        dur = {
            "resting_tachycardia": int(rng.integers(35, 120)),
            "low_spo2_episode": int(rng.integers(30, 90)),
            "autonomic_stress": int(rng.integers(45, 150)),
            "illness_like_drift": int(rng.integers(480, 840)),
        }[et]
        start = int(rng.integers(lo, hi - dur)) if hi - dur > lo else lo
        # sustained *physiological* events are placed away from vigorous workouts
        if (intensity[start:start + dur] > 0.5).any():
            continue
        if any(not (start + dur + 120 < e["start"] or start > e["start"] + e["dur"] + 120) for e in events):
            continue
        compound = bool(hot[start:start + dur].mean() > 0.5)
        events.append({"event_id": len(events) + 1, "type": et, "start": start, "dur": dur, "compound_ctx": compound})
    return sorted(events, key=lambda e: e["start"])


def simulate_user(p: UserProfile, env_city: pd.DataFrame, start: pd.Timestamp, days: int, rng: np.random.Generator,
                  baseline_days: int, inject_events: bool = True, artifact_rate: float = 3.0,
                  wear_gap_rate: float = 0.8) -> Tuple[pd.DataFrame, List[Dict]]:
    n = days * 1440
    idx = pd.date_range(start, periods=n, freq="1min")  # tz-aware local
    local_h = idx.hour.values + idx.minute.values / 60.0
    start_local_hour = start.hour + start.minute / 60.0
    sleep, inten, at_work = _schedule(days, start_local_hour, p, rng, int(start.weekday()))

    # ---- location & environment at the user's position
    lat = p.home_lat + (p.work_lat - p.home_lat) * at_work
    lon = p.home_lon + (p.work_lon - p.home_lon) * at_work
    lat = lat + rng.normal(0, 4e-5, n)
    lon = lon + rng.normal(0, 4e-5, n)
    f_home = _cell_factor(p.home_lat, p.home_lon)
    f_work = _cell_factor(p.work_lat, p.work_lon)
    factor = f_home * (1 - at_work) + f_work * at_work
    pm25 = env_city["pm25"].values * factor * np.exp(_ar1(n, 0.995, 0.05, rng))
    temp = env_city["temp"].values + _ar1(n, 0.99, 0.3, rng)
    hum = np.clip(env_city["hum"].values + _ar1(n, 0.99, 2.0, rng), 15, 99)
    pm10 = pm25 * (1.5 + 0.2 * rng.random()) + rng.normal(0, 3, n)
    aqi = aqi_from_pm25(pm25)

    heat_x = np.maximum(0.0, temp - 30.0)
    pm_x = np.maximum(0.0, pm25 - 60.0)

    # ---- physiology (ground-truth generative model)
    inten_f = _lowpass(inten, 3.0)
    linger = _lowpass(inten, 12.0)
    awake_circ = 2.0 * np.sin(2 * np.pi * (local_h - 10.0) / 24.0)
    # sleep HR slowly rises toward morning
    sleep_prog = _lowpass(sleep.astype(float), 180.0)
    day_id = (np.arange(n) + int(round(start_local_hour * 60))) // 1440
    d_off_hr = rng.normal(0, 1.8, day_id.max() + 2)[day_id]
    d_off_hrv = rng.normal(0, 0.08, day_id.max() + 2)[day_id]

    hr_rest = np.where(sleep, p.rhr_awake - p.sleep_drop + 2.5 * sleep_prog, p.rhr_awake + awake_circ)
    hr = hr_rest + 62.0 * p.fitness * inten_f ** 1.1 + 22.0 * p.fitness * linger
    hr = hr + d_off_hr + _ar1(n, 0.9, 1.6, rng)
    hr = hr + p.heat_sens * 0.8 * heat_x + p.pm_sens * 0.03 * pm_x

    ln_hrv = np.log(p.hrv_base) + np.where(sleep, 0.25, 0.0) - 1.1 * inten_f - 0.6 * linger
    ln_hrv = ln_hrv + d_off_hrv + _ar1(n, 0.8, 0.10, rng)
    ln_hrv = ln_hrv - p.heat_sens * 0.020 * heat_x - p.pm_sens * 0.0020 * pm_x

    spo2 = p.spo2_base - np.where(sleep, 0.4, 0.0) + _ar1(n, 0.5, 0.55, rng) - p.pm_sens * 0.002 * np.maximum(0, pm25 - 100)

    # ---- sustained events with ground truth
    events = _place_events(n, days, baseline_days, inten, pd.DataFrame({"temp": temp, "pm25": pm25}), rng) if inject_events else []
    gt_event = np.zeros(n, dtype=np.int8)
    gt_event_id = np.zeros(n, dtype=np.int32)
    gt_event_type = np.array([""] * n, dtype=object)
    for ev in events:
        env_ = _trapezoid(n, ev["start"], ev["dur"], ramp=10)
        t = ev["type"]
        if t == "resting_tachycardia":
            hr += env_ * rng.uniform(18, 32)
            ln_hrv -= env_ * 0.25
        elif t == "low_spo2_episode":
            spo2 -= env_ * rng.uniform(4.5, 8.0)
            hr += env_ * rng.uniform(4, 10)
        elif t == "autonomic_stress":
            ln_hrv -= env_ * rng.uniform(0.45, 0.75)
            hr += env_ * rng.uniform(8, 14)
        elif t == "illness_like_drift":
            hr += env_ * rng.uniform(6, 9)
            ln_hrv -= env_ * rng.uniform(0.20, 0.30)
            spo2 -= env_ * rng.uniform(1.0, 2.0)
        m = env_ > 0.5
        gt_event[m] = 1
        gt_event_id[m] = ev["event_id"]
        gt_event_type[m] = t
        ev["start_ts"] = idx[ev["start"]]
        ev["end_ts"] = idx[min(n - 1, ev["start"] + ev["dur"])]

    # ---- finalise signals
    hr = np.clip(hr, 35, 210)
    hrv = np.clip(np.exp(ln_hrv), 5, 200)
    spo2 = np.clip(spo2, 80, 100)
    steps = np.where(sleep, 0, rng.poisson(np.where(inten > 0, inten * 170.0, 0.8))).astype(float)

    # ---- sensor artifacts (short glitches) with labels
    gt_art = np.zeros(n, dtype=np.int8)
    n_art = int(rng.poisson(artifact_rate * days))
    for _ in range(n_art):
        s = int(rng.integers(0, n - 6))
        d = int(rng.integers(1, 6))
        kind = rng.choice(["hr_spike", "spo2_dropout", "hrv_outlier"])
        if kind == "hr_spike":
            hr[s:s + d] = rng.uniform(140, 190)
        elif kind == "spo2_dropout":
            spo2[s:s + d] = rng.uniform(70, 85)
        else:
            hrv[s:s + d] = hrv[s:s + d] * rng.uniform(2.5, 4.0)
        gt_art[s:s + d] = 1

    hr = np.round(hr).astype(float)
    spo2 = np.round(spo2).astype(float)
    hrv = np.round(hrv, 1)

    # ---- missingness: wear gaps + random drops + intermittent SpO2/HRV
    phys_missing = np.zeros(n, dtype=bool)
    for _ in range(int(rng.poisson(wear_gap_rate * days))):
        s = int(rng.integers(0, n - 30))
        phys_missing[s:s + int(rng.integers(20, 121))] = True
    hr[phys_missing | (rng.random(n) < 0.02)] = np.nan
    steps[phys_missing] = np.nan
    hrv[phys_missing | (rng.random(n) < 0.10)] = np.nan
    spo2_miss = rng.random(n) < np.where(sleep, 0.10, 0.35)
    spo2[phys_missing | spo2_miss] = np.nan

    gt_ctx = ((temp >= 33.0) | (pm25 >= 130.0)).astype(np.int8)
    gt_act = np.where(sleep, "sleep", np.where(inten > 0.5, "vigorous", np.where(inten > 0.1, "light", "rest")))

    df = pd.DataFrame(
        {
            "timestamp": idx.tz_convert("UTC"),
            "user_id": p.user_id,
            "hr": hr,
            "hrv": hrv,
            "spo2": spo2,
            "steps": steps,
            "sleep": sleep.astype(int),
            "lat": np.round(lat, 6),
            "lon": np.round(lon, 6),
            "ambient_temp": np.round(temp, 2),
            "humidity": np.round(hum, 1),
            "pm25": np.round(pm25, 1),
            "pm10": np.round(np.maximum(pm10, pm25), 1),
            "aqi": np.round(aqi, 0),
            "gt_event": gt_event,
            "gt_event_id": gt_event_id,
            "gt_event_type": gt_event_type,
            "gt_artifact": gt_art,
            "gt_ctx_episode": gt_ctx,
            "gt_activity": gt_act,
        }
    )
    for ev in events:
        ev["user_id"] = p.user_id
    return df, events


# --------------------------------------------------------------------------- dataset
def generate_dataset(n_users: int = 6, days: int = 14, seed: int = 0, baseline_days: int = 5,
                     start: str = "2026-10-05 00:00", tz: str = "Asia/Kolkata", inject_events: bool = True,
                     artifact_rate: float = 3.0, wear_gap_rate: float = 0.8
                     ) -> Tuple[pd.DataFrame, pd.DataFrame, List[UserProfile]]:
    """Generate ``n_users`` people living in one city for ``days`` days at 1-minute resolution.

    Returns ``(raw_df, events_df, profiles)``.  ``raw_df`` contains the observable columns
    (hr, hrv, spo2, steps, sleep, lat, lon, environment) *plus* ``gt_*`` truth columns that the
    detection pipeline never reads.
    """
    rng = np.random.default_rng(seed)
    start_ts = pd.Timestamp(start, tz=tz)
    n_min = days * 1440
    env_city = make_city_env(n_min, start_ts.hour + start_ts.minute / 60.0, days, rng)
    frames, events, profiles = [], [], []
    for i in range(n_users):
        prof = make_profile(i, rng)
        sub = np.random.default_rng(rng.integers(0, 2 ** 31 - 1))
        df, ev = simulate_user(prof, env_city, start_ts, days, sub, baseline_days, inject_events=inject_events,
                               artifact_rate=artifact_rate, wear_gap_rate=wear_gap_rate)
        frames.append(df)
        events.extend(ev)
        profiles.append(prof)
    raw = pd.concat(frames, ignore_index=True)
    ev_df = pd.DataFrame(events)
    if not ev_df.empty:
        ev_df = ev_df.rename(columns={"type": "event_type"})[
            ["user_id", "event_id", "event_type", "start_ts", "end_ts", "dur", "compound_ctx"]
        ]
        ev_df["start_ts"] = pd.to_datetime(ev_df["start_ts"], utc=True)
        ev_df["end_ts"] = pd.to_datetime(ev_df["end_ts"], utc=True)
    else:
        ev_df = pd.DataFrame(columns=["user_id", "event_id", "event_type", "start_ts", "end_ts", "dur", "compound_ctx"])
    return raw, ev_df, profiles


OBSERVABLE_COLUMNS = ["timestamp", "user_id", "hr", "hrv", "spo2", "steps", "sleep", "lat", "lon",
                      "ambient_temp", "humidity", "pm25", "pm10", "aqi"]


def drop_truth(df: pd.DataFrame) -> pd.DataFrame:
    return df[[c for c in df.columns if not c.startswith("gt_")]].copy()


# --------------------------------------------------------------------------- CLI
def _post_rows(url: str, df: pd.DataFrame, rate_hz: float, token: str | None = None,
               api_key: str | None = None) -> None:  # pragma: no cover - network helper
    """Stream rows to the API. With a device ``api_key`` rows are stored under the key's owner (user_id dropped);
    with an admin ``token`` the simulator's user ids are kept."""
    import time
    from urllib import request, error
    if not url.startswith(("http://", "https://")):
        raise ValueError("--post-url must be an http(s) URL")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif api_key:
        headers["X-API-Key"] = api_key
    cols = [c for c in OBSERVABLE_COLUMNS if c in df.columns and not (api_key and not token and c == "user_id")]
    for _, row in df[cols].iterrows():
        body = {k: (None if pd.isna(v) else (v.isoformat() if hasattr(v, "isoformat") else v)) for k, v in row.items()}
        req = request.Request(url, data=json.dumps(body, default=str).encode(), headers=headers, method="POST")
        try:
            request.urlopen(req, timeout=5).read()  # nosec B310 - scheme validated above
        except error.URLError as e:
            print("POST failed:", e)
        if rate_hz > 0:
            time.sleep(1.0 / rate_hz)


def main() -> None:  # pragma: no cover
    ap = argparse.ArgumentParser(description="Envital+ labeled wearable/environment simulator")
    ap.add_argument("--users", type=int, default=6)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", type=str, default="data/samples/sim.csv", help="CSV (with gt_* columns) or .jsonl")
    ap.add_argument("--events-out", type=str, default=None)
    ap.add_argument("--no-truth", action="store_true", help="drop gt_* columns (what a real device would send)")
    ap.add_argument("--post-url", type=str, default=None, help="stream rows to POST /ingest_event")
    ap.add_argument("--post-rate", type=float, default=0.0, help="rows per second when posting (0 = as fast as possible)")
    ap.add_argument("--api-key", type=str, default=os.getenv("ENVITAL_API_KEY"), help="device key (X-API-Key); rows go to its owner")
    ap.add_argument("--token", type=str, default=os.getenv("ENVITAL_TOKEN"), help="admin access token; keeps simulator user ids")
    args = ap.parse_args()
    raw, ev, _ = generate_dataset(args.users, args.days, args.seed)
    out = drop_truth(raw) if args.no_truth else raw
    if args.out.endswith(".jsonl"):
        out.to_json(args.out, orient="records", lines=True, date_format="iso")
    else:
        out.to_csv(args.out, index=False)
    if args.events_out:
        ev.to_csv(args.events_out, index=False)
    print(f"wrote {len(out):,} rows, {len(ev)} labeled events -> {args.out}")
    if args.post_url:
        _post_rows(args.post_url, drop_truth(raw), args.post_rate, token=args.token, api_key=args.api_key)


if __name__ == "__main__":  # pragma: no cover
    main()
