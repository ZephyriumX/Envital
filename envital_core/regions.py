"""Region (H3 tile) analysis shared by the API and the dashboard.

Input is a frame of scored 5-minute windows with these columns (extra columns are ignored):
``user_id, window_start, tier_rank, hr_mean, hrv_mean, spo2_mean, pm25_mean, ambient_temp_mean, score, state``.

``flagged`` means the window belongs to an alert of tier WATCH or higher (tier_rank >= 2): an unusual,
persistent change for that person that their surroundings did not explain.
"""
from __future__ import annotations

from typing import Dict, List, Optional

import h3
import numpy as np
import pandas as pd

FLAG_RANK = 2
METRICS = {"hr_mean": "avg_hr", "hrv_mean": "avg_hrv", "spo2_mean": "avg_spo2", "pm25_mean": "avg_pm25",
           "ambient_temp_mean": "avg_temp", "score": "avg_score"}


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) or np.isinf(f) else round(f, 2)


def summarise(w: pd.DataFrame) -> Dict:
    """Headline numbers for a set of windows."""
    if w.empty:
        return {"windows": 0, "users": 0, "flagged_share": None, **{v: None for v in METRICS.values()}}
    out = {"windows": int(len(w)), "users": int(w["user_id"].nunique()),
           "flagged_share": _num((w["tier_rank"].fillna(0) >= FLAG_RANK).mean())}
    for col, name in METRICS.items():
        out[name] = _num(w[col].mean()) if col in w else None
    return out


def region_profile(tile_w: pd.DataFrame, city_w: pd.DataFrame, tile_id: str, tz: str = "Asia/Kolkata") -> Dict:
    """Everything the region panel needs: the tile vs the whole city, by hour of day, by activity."""
    lat, lon = h3.cell_to_latlng(tile_id)
    region, city = summarise(tile_w), summarise(city_w)
    hourly: List[Dict] = []
    if not tile_w.empty:
        local = pd.to_datetime(tile_w["window_start"], utc=True).dt.tz_convert(tz)
        c_local = pd.to_datetime(city_w["window_start"], utc=True).dt.tz_convert(tz)
        t = tile_w.assign(hour=local.dt.hour.values, flagged=(tile_w["tier_rank"].fillna(0) >= FLAG_RANK).values)
        c = city_w.assign(hour=c_local.dt.hour.values, flagged=(city_w["tier_rank"].fillna(0) >= FLAG_RANK).values)
        th = t.groupby("hour").agg(windows=("flagged", "size"), flagged_share=("flagged", "mean"),
                                   avg_pm25=("pm25_mean", "mean"), avg_temp=("ambient_temp_mean", "mean"))
        ch = c.groupby("hour").agg(city_flagged_share=("flagged", "mean"))
        prof = th.join(ch, how="left").reindex(range(24))
        hourly = [{"hour": int(h), **{k: _num(v) for k, v in row.items()}} for h, row in prof.iterrows()]
    states = (tile_w["state"].value_counts(normalize=True).round(3).to_dict() if "state" in tile_w and not tile_w.empty else {})
    tiers = (tile_w["tier_rank"].fillna(0).astype(int).value_counts().sort_index().to_dict() if not tile_w.empty else {})
    return {"tile_id": tile_id, "lat": round(lat, 5), "lon": round(lon, 5), "region": region, "city": city,
            "hourly": hourly, "activity_mix": {str(k): float(v) for k, v in states.items()},
            "tier_counts": {int(k): int(v) for k, v in tiers.items()},
            "neighbours": sorted(set(h3.grid_disk(tile_id, 1)) - {tile_id})}


def coarsen(profile: Dict) -> Dict:
    """Round values for non-admin viewers, so small differences can't single anyone out."""
    def r(v, step):
        return None if v is None else round(round(v / step) * step, 3)
    steps = {"windows": 10, "flagged_share": 0.02, "avg_hr": 1, "avg_hrv": 1, "avg_spo2": 0.5, "avg_pm25": 5,
             "avg_temp": 1, "avg_score": 0.25, "city_flagged_share": 0.02}
    for part in ("region", "city"):
        profile[part] = {k: (r(v, steps[k]) if k in steps else v) for k, v in profile[part].items()}
    profile["hourly"] = [{k: (r(v, steps[k]) if k in steps else v) for k, v in h.items()} for h in profile["hourly"]]
    profile["tier_counts"] = {k: int(r(v, 10)) for k, v in profile["tier_counts"].items()}
    return profile
