"""H3 helpers shared by the dashboard and API."""
from __future__ import annotations

from typing import Dict

import h3
import numpy as np
import pandas as pd

from .alerts import TIER_ORDER


def tile_polygon(cell: str) -> Dict:
    coords = [[lng, lat] for lat, lng in h3.cell_to_boundary(cell)]
    coords.append(coords[0])
    return {"type": "Polygon", "coordinates": [coords]}


def tiles_geojson(windows: pd.DataFrame) -> Dict:
    """Aggregate scored windows into H3 tiles (mean vitals, mean deviation, highest alert tier)."""
    w = windows[windows["tile_id"].notna()]
    if w.empty:
        return {"type": "FeatureCollection", "features": []}
    inv = {v: k for k, v in TIER_ORDER.items()}
    rank = w["alert_tier"].map(TIER_ORDER).fillna(0).astype(int)
    g = w.assign(_rank=rank).groupby("tile_id").agg(
        count=("hr_mean", "size"), users=("user_id", "nunique"), avg_hr=("hr_mean", "mean"), avg_spo2=("spo2_mean", "mean"),
        avg_deviation_score=("S", "mean"), max_rank=("_rank", "max"), avg_pm25=("pm25_mean", "mean"), avg_temp=("ambient_temp_mean", "mean"),
        flagged_share=("_rank", lambda r: float((r >= 2).mean())), avg_hrv=("hrv_mean", "mean"),
    ).reset_index()
    feats = []
    for r in g.itertuples(index=False):
        feats.append({"type": "Feature", "geometry": tile_polygon(r.tile_id), "properties": {
            "h3_index": r.tile_id, "count": int(r.count), "users": int(r.users),
            "avg_hr": None if np.isnan(r.avg_hr) else round(float(r.avg_hr), 1),
            "avg_spo2": None if np.isnan(r.avg_spo2) else round(float(r.avg_spo2), 1),
            "avg_deviation_score": None if np.isnan(r.avg_deviation_score) else round(float(r.avg_deviation_score), 2),
            "max_tier": inv[int(r.max_rank)], "max_tier_rank": int(r.max_rank),
            "avg_pm25": None if np.isnan(r.avg_pm25) else round(float(r.avg_pm25), 1),
            "avg_temp": None if np.isnan(r.avg_temp) else round(float(r.avg_temp), 1),
            "flagged_share": round(float(r.flagged_share), 4),
            "avg_hrv": None if np.isnan(r.avg_hrv) else round(float(r.avg_hrv), 1),
            "lat": round(h3.cell_to_latlng(r.tile_id)[0], 5), "lon": round(h3.cell_to_latlng(r.tile_id)[1], 5)}})
    return {"type": "FeatureCollection", "features": feats}
