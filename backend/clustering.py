"""Spatial clustering of unusual windows (DBSCAN, haversine metric).  GET /clusters."""
from __future__ import annotations

import math
from typing import Any, Dict, Optional

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from sklearn.cluster import DBSCAN
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session
from backend.models import Account, UserWindow
from backend.security import current_account
from backend.settings import settings
from envital_core.alerts import TIER_ORDER

router = APIRouter()
EARTH_RADIUS_M = 6371000.0


@router.get("/clusters", tags=["geo"])
async def clusters(
    bbox: Optional[str] = Query(None, description="min_lon,min_lat,max_lon,max_lat"),
    eps_meters: int = Query(300, ge=10, le=5000),
    min_samples: int = Query(3, ge=1, le=100),
    min_tier: str = Query("WATCH", pattern="^(INFO|WATCH|ELEVATED|HIGH)$"),
    limit: int = Query(5000, ge=1, le=20000),
    acc: Account = Depends(current_account),
    session: AsyncSession = Depends(get_session),
):
    """Cluster windows that belong to an alert of at least ``min_tier``.  Noise points are dropped.

    Non-admins only see clusters with at least MIN_TILE_USERS distinct users."""
    W = UserWindow   # only the columns DBSCAN needs; loading whole ORM rows was the bottleneck
    stmt = select(W.user_id, W.lat_mean, W.lon_mean, W.tier_rank, W.anomaly_score).where(
        W.lat_mean.isnot(None), W.lon_mean.isnot(None), W.tier_rank >= TIER_ORDER[min_tier])
    if bbox:
        try:
            a, b, c, d = [float(x) for x in bbox.split(",")]
        except Exception:
            raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
        stmt = stmt.where(UserWindow.lon_mean.between(a, c), UserWindow.lat_mean.between(b, d))
    if not acc.is_admin:   # coarse clusters only: no tiny eps / single-window clusters around one person
        eps_meters, min_samples = max(eps_meters, 250), max(min_samples, 5)
    rows = (await session.execute(stmt.order_by(W.window_start.desc()).limit(limit))).all()
    if not rows:
        return {"type": "FeatureCollection", "features": []}
    coords = np.radians(np.array([[r.lat_mean, r.lon_mean] for r in rows]))
    labels = DBSCAN(eps=eps_meters / EARTH_RADIUS_M, min_samples=min_samples, metric="haversine").fit_predict(coords)
    feats = []
    for lab in sorted(set(labels) - {-1}):
        idx = np.where(labels == lab)[0]
        members = [rows[i] for i in idx]
        if not acc.is_admin and len({m.user_id for m in members}) < settings.min_tile_users:
            continue
        feats.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [float(np.mean([m.lon_mean for m in members])), float(np.mean([m.lat_mean for m in members]))]},
            "properties": {
                "cluster_id": int(lab), "windows": len(members), "users": len({m.user_id for m in members}),
                "max_tier_rank": int(max(m.tier_rank or 0 for m in members)),
                "mean_deviation_score": float(np.nanmean([m.anomaly_score if m.anomaly_score is not None else np.nan for m in members])),
            },
        })
    return {"type": "FeatureCollection", "features": feats, "noise_points": int((labels == -1).sum())}
