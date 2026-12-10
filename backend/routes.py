"""HTTP API for Envital+.

Ingest      POST /ingest_event, POST /ingest_batch
Analysis    POST /analyze, GET /alerts, GET /alerts/{id}, GET /users, GET /users/{id}/status|timeline|recovery
Geo         GET /points, GET /city_heatmap, GET /clusters
Research    GET /analysis/environment, GET /config
Interop     GET /evacusense/health_risk   (interface contract only; not integrated)
Demo        POST /demo/seed               (generate labelled synthetic data into the DB)
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import h3
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.analysis import as_utc, run_analysis
from backend.database import get_session
from backend.models import AlertRecord, AnalysisResult, RawEvent, RecoveryRecord, UserWindow
from envital_core import Config, DISCLAIMER
from envital_core.alerts import TIER_ORDER
from envital_core.evacusense import build_health_risk_payload

logger = logging.getLogger("envital.api")
router = APIRouter()
H3_RES = 8


# ------------------------------------------------------------------ schemas
class IngestEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    id: Optional[str] = None
    timestamp: str
    user_id: str
    hr: Optional[float] = None
    hrv: Optional[float] = None
    spo2: Optional[float] = None
    steps: Optional[float] = None
    sleep: Optional[int] = None
    lat: float
    lon: float
    ambient_temp: Optional[float] = None
    humidity: Optional[float] = None
    pm25: Optional[float] = None
    pm10: Optional[float] = None
    noise: Optional[float] = Field(None, validation_alias=AliasChoices("noise", "noise_db"))
    aqi: Optional[float] = None


class IngestBatch(BaseModel):
    events: List[IngestEvent] = Field(..., max_length=5000)


def _parse_ts(s: str) -> datetime:
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        raise HTTPException(status_code=400, detail="timestamp must be ISO8601, e.g. 2026-10-12T15:49:00Z")
    return as_utc(d)


def _row(e: IngestEvent) -> Dict[str, Any]:
    if not (-90 <= e.lat <= 90 and -180 <= e.lon <= 180):
        raise HTTPException(status_code=422, detail="lat/lon out of range")
    ts = _parse_ts(e.timestamp)
    return {
        "id": e.id or f"{e.user_id}|{ts.strftime('%Y%m%dT%H%M%S')}",
        "timestamp": ts, "user_id": e.user_id, "hr": e.hr, "hrv": e.hrv, "spo2": e.spo2, "steps": e.steps,
        "sleep": e.sleep, "lat": e.lat, "lon": e.lon, "tile_id": h3.latlng_to_cell(e.lat, e.lon, H3_RES),
        "ambient_temp": e.ambient_temp, "humidity": e.humidity, "pm25": e.pm25, "pm10": e.pm10,
        "noise": e.noise, "aqi": e.aqi,
    }


# ------------------------------------------------------------------ ingest
@router.post("/ingest_event", status_code=status.HTTP_201_CREATED, tags=["ingest"])
async def ingest_event(event: IngestEvent, session: AsyncSession = Depends(get_session)):
    row = _row(event)
    exists = await session.scalar(select(RawEvent.id).where(RawEvent.id == row["id"]))
    if exists:
        return {"status": "duplicate_ignored", "id": row["id"]}
    await session.execute(insert(RawEvent), [row])
    await session.commit()
    return {"status": "ok", "id": row["id"]}


@router.post("/ingest_batch", status_code=status.HTTP_201_CREATED, tags=["ingest"])
async def ingest_batch(batch: IngestBatch, session: AsyncSession = Depends(get_session)):
    rows = [_row(e) for e in batch.events]
    ids = [r["id"] for r in rows]
    existing = set((await session.execute(select(RawEvent.id).where(RawEvent.id.in_(ids)))).scalars().all()) if ids else set()
    seen, fresh = set(existing), []
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"]); fresh.append(r)
    if fresh:
        await session.execute(insert(RawEvent), fresh)
        await session.commit()
    return {"status": "ok", "inserted": len(fresh), "duplicates_ignored": len(rows) - len(fresh)}


# ------------------------------------------------------------------ analysis
@router.post("/analyze", tags=["analysis"])
async def analyze(user_id: Optional[str] = None, association: bool = True, session: AsyncSession = Depends(get_session)):
    """(Re)compute windows, baselines, alerts and recovery from the stored raw events."""
    return await run_analysis(session, user_id=user_id, with_association=association)


def _alert_dict(a: AlertRecord, full: bool = False) -> Dict[str, Any]:
    d = {
        "alert_id": a.alert_id, "user_id": a.user_id, "kind": a.kind, "tier": a.tier, "tier_at_open": a.tier_at_open,
        "start": as_utc(a.start).isoformat(), "end": as_utc(a.end).isoformat(),
        "opened_at": as_utc(a.opened_at).isoformat() if a.opened_at else None,
        "duration_min": a.duration_min, "n_flagged": a.n_flagged, "S_median": a.s_median,
        "context_explained_fraction": a.ctx_fraction, "confidence": {"score": a.confidence_score, "label": a.confidence_label},
        "guardrail": a.guardrail, "min_spo2": a.min_spo2, "lat": a.lat, "lon": a.lon, "tile_id": a.tile_id,
        "headline": (a.details or {}).get("explanation", {}).get("headline"),
    }
    if full:
        d.update(a.details or {})
    return d


@router.get("/alerts", tags=["alerts"])
async def list_alerts(user_id: Optional[str] = None, min_tier: str = Query("INFO", pattern="^(INFO|WATCH|ELEVATED|HIGH)$"),
                      kind: Optional[str] = Query(None, pattern="^(physiological_deviation|context_associated_shift)$"),
                      limit: int = Query(200, ge=1, le=2000), session: AsyncSession = Depends(get_session)):
    stmt = select(AlertRecord)
    if user_id:
        stmt = stmt.where(AlertRecord.user_id == user_id)
    if kind:
        stmt = stmt.where(AlertRecord.kind == kind)
    tiers = [t for t, r in TIER_ORDER.items() if r >= TIER_ORDER[min_tier]]
    stmt = stmt.where(AlertRecord.tier.in_(tiers)).order_by(AlertRecord.start.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return {"count": len(rows), "alerts": [_alert_dict(a) for a in rows], "disclaimer": DISCLAIMER}


@router.get("/alerts/{alert_id:path}", tags=["alerts"])
async def get_alert(alert_id: str, session: AsyncSession = Depends(get_session)):
    a = await session.get(AlertRecord, alert_id)
    if not a:
        raise HTTPException(status_code=404, detail="alert not found")
    return _alert_dict(a, full=True)


async def _as_of(session: AsyncSession) -> Optional[datetime]:
    v = await session.scalar(select(func.max(UserWindow.window_end)))
    return as_utc(v) if v else None


@router.get("/users", tags=["users"])
async def list_users(session: AsyncSession = Depends(get_session)):
    as_of = await _as_of(session)
    rows = (await session.execute(
        select(UserWindow.user_id, func.count(), func.max(UserWindow.window_end), func.max(UserWindow.tier_rank))
        .group_by(UserWindow.user_id).order_by(UserWindow.user_id))).all()
    inv = {v: k for k, v in TIER_ORDER.items()}
    return {"as_of": as_of.isoformat() if as_of else None,
            "users": [{"user_id": u, "windows": n, "last_window_end": as_utc(e).isoformat(), "peak_tier": inv.get(t or 0, "NONE")}
                      for u, n, e, t in rows]}


@router.get("/users/{user_id}/status", tags=["users"])
async def user_status(user_id: str, active_within_min: int = 60, session: AsyncSession = Depends(get_session)):
    last = (await session.execute(select(UserWindow).where(UserWindow.user_id == user_id)
                                  .order_by(UserWindow.window_start.desc()).limit(1))).scalars().first()
    if not last:
        raise HTTPException(status_code=404, detail="no data for user")
    cutoff = as_utc(last.window_end) - timedelta(minutes=active_within_min)
    alerts = (await session.execute(select(AlertRecord).where(AlertRecord.user_id == user_id, AlertRecord.end >= cutoff)
                                    .order_by(AlertRecord.end.desc()))).scalars().all()
    act = [a for a in alerts if a.kind == "physiological_deviation"]
    info = [a for a in alerts if a.kind != "physiological_deviation"]
    top = max(act, key=lambda a: TIER_ORDER[a.tier]) if act else None
    return {
        "user_id": user_id, "as_of": as_utc(last.window_end).isoformat(),
        "current_tier": top.tier if top else ("INFO" if info else "NONE"),
        "active_alert": _alert_dict(top, full=True) if top else None,
        "context_notes": [_alert_dict(a) for a in info],
        "latest_window": {"hr_mean": last.hr_mean, "hrv_mean": last.hrv_mean, "spo2_mean": last.spo2_mean,
                          "expected_hr": last.baseline_hr_hour, "score": last.anomaly_score, "state": (last.anomaly_flags or {}).get("state")},
        "disclaimer": DISCLAIMER,
    }


@router.get("/users/{user_id}/timeline", tags=["users"])
async def user_timeline(user_id: str, hours: int = Query(48, ge=1, le=720), session: AsyncSession = Depends(get_session)):
    end = await session.scalar(select(func.max(UserWindow.window_end)).where(UserWindow.user_id == user_id))
    if not end:
        raise HTTPException(status_code=404, detail="no data for user")
    start = as_utc(end) - timedelta(hours=hours)
    rows = (await session.execute(select(UserWindow).where(UserWindow.user_id == user_id, UserWindow.window_start >= start)
                                  .order_by(UserWindow.window_start))).scalars().all()
    return {"user_id": user_id, "windows": [{
        "t": as_utc(r.window_start).isoformat(), "hr": r.hr_mean, "hrv": r.hrv_mean, "spo2": r.spo2_mean,
        "expected_hr": r.baseline_hr_hour, "score": r.anomaly_score, "tier_rank": r.tier_rank,
        "temp": r.ambient_temp_mean, "pm25": r.pm25_mean, "steps": r.steps_sum,
        "state": (r.anomaly_flags or {}).get("state")} for r in rows]}


@router.get("/users/{user_id}/recovery", tags=["users"])
async def user_recovery(user_id: str, session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(RecoveryRecord).where(RecoveryRecord.user_id == user_id)
                                  .order_by(RecoveryRecord.night_of))).scalars().all()
    return {"user_id": user_id, "nights": [{"night_of": r.night_of, "status": r.status, "score": r.score,
                                            "label": r.label, **(r.details or {})} for r in rows]}


# ------------------------------------------------------------------ geo
@router.get("/points", tags=["geo"])
async def points(bbox: Optional[str] = Query(None, description="min_lon,min_lat,max_lon,max_lat"),
                 min_tier: int = Query(0, ge=0, le=4), limit: int = Query(1000, ge=1, le=5000),
                 session: AsyncSession = Depends(get_session)):
    stmt = select(UserWindow).where(UserWindow.lat_mean.isnot(None), UserWindow.lon_mean.isnot(None), UserWindow.tier_rank >= min_tier)
    if bbox:
        try:
            a, b, c, d = [float(x) for x in bbox.split(",")]
        except Exception:
            raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
        stmt = stmt.where(UserWindow.lon_mean.between(a, c), UserWindow.lat_mean.between(b, d))
    rows = (await session.execute(stmt.order_by(UserWindow.window_start.desc()).limit(limit))).scalars().all()
    inv = {v: k for k, v in TIER_ORDER.items()}
    return {"type": "FeatureCollection", "features": [{
        "type": "Feature", "geometry": {"type": "Point", "coordinates": [r.lon_mean, r.lat_mean]},
        "properties": {"id": r.id, "user_id": r.user_id, "hr_mean": r.hr_mean, "spo2_mean": r.spo2_mean,
                       "anomaly_score": r.anomaly_score, "tier": inv.get(r.tier_rank or 0), "window_start": as_utc(r.window_start).isoformat()}}
        for r in rows]}


def tile_polygon(cell: str) -> Dict:
    coords = [[lng, lat] for lat, lng in h3.cell_to_boundary(cell)]
    coords.append(coords[0])
    return {"type": "Polygon", "coordinates": [coords]}


@router.get("/city_heatmap", tags=["geo"])
async def city_heatmap(hours: int = Query(24 * 14, ge=1, le=24 * 60), limit: int = Query(1000, ge=1, le=10000),
                       session: AsyncSession = Depends(get_session)):
    """H3 tiles with mean vitals, mean deviation score and the highest alert tier seen in the period."""
    end = await _as_of(session)
    if end is None:
        return {"type": "FeatureCollection", "features": []}
    start = end - timedelta(hours=hours)
    stmt = (select(UserWindow.tile_id, func.count(), func.count(func.distinct(UserWindow.user_id)), func.avg(UserWindow.hr_mean),
                   func.avg(UserWindow.spo2_mean), func.avg(UserWindow.anomaly_score), func.max(UserWindow.tier_rank),
                   func.avg(UserWindow.pm25_mean), func.avg(UserWindow.ambient_temp_mean))
            .where(UserWindow.tile_id.isnot(None), UserWindow.window_start >= start).group_by(UserWindow.tile_id).limit(limit))
    inv = {v: k for k, v in TIER_ORDER.items()}
    feats = []
    for tile, n, users, hr, spo2, score, tier, pm, temp in (await session.execute(stmt)).all():
        try:
            geom = tile_polygon(tile)
        except Exception:
            logger.warning("bad tile id %s", tile)
            continue
        feats.append({"type": "Feature", "geometry": geom, "properties": {
            "h3_index": tile, "resolution": H3_RES, "count": n, "users": users, "avg_hr": hr, "avg_spo2": spo2,
            "avg_deviation_score": score, "max_tier": inv.get(tier or 0, "NONE"), "max_tier_rank": tier or 0,
            "avg_pm25": pm, "avg_temp": temp}})
    return {"type": "FeatureCollection", "features": feats}


# ------------------------------------------------------------------ research / interop
@router.get("/analysis/environment", tags=["research"])
async def environment_analysis(session: AsyncSession = Depends(get_session)):
    row = await session.get(AnalysisResult, "association")
    if not row:
        raise HTTPException(status_code=404, detail="run POST /analyze first")
    return row.value


@router.get("/config", tags=["research"])
async def get_config():
    return {"config": Config().to_dict(), "disclaimer": DISCLAIMER}


@router.get("/evacusense/health_risk", tags=["interop"])
async def evacusense_health_risk(active_within_min: int = Query(60, ge=1, le=1440), session: AsyncSession = Depends(get_session)):
    """Payload EvacuSense could consume. INTERFACE CONTRACT ONLY - no integration exists."""
    rows = (await session.execute(select(AlertRecord).where(AlertRecord.kind == "physiological_deviation"))).scalars().all()
    as_of = await _as_of(session)
    recs = []
    for a in rows:
        d = a.details or {}
        recs.append({"user_id": a.user_id, "kind": a.kind, "tier": a.tier, "start": pd.Timestamp(as_utc(a.start)), "end": pd.Timestamp(as_utc(a.end)),
                     "duration_min": a.duration_min, "confidence": d.get("confidence", {"label": a.confidence_label, "score": a.confidence_score}),
                     "metrics": d.get("metrics"), "min_spo2": a.min_spo2, "lat": a.lat, "lon": a.lon, "tile_id": a.tile_id})
    df = pd.DataFrame(recs)
    return build_health_risk_payload(df, as_of=pd.Timestamp(as_of) if as_of else None, active_within_min=active_within_min)


# ------------------------------------------------------------------ demo
@router.post("/demo/seed", tags=["demo"])
async def demo_seed(users: int = Query(4, ge=1, le=10), days: int = Query(14, ge=7, le=21), seed: int = 0,
                    reset: bool = True, session: AsyncSession = Depends(get_session)):
    """Generate labelled synthetic data directly in the DB and analyse it (free-tier friendly demo)."""
    if os.getenv("ENABLE_DEMO_SEED", "true").lower() != "true":
        raise HTTPException(status_code=403, detail="demo seeding disabled")
    from sqlalchemy import delete
    from envital_core.simulator import generate_dataset, drop_truth
    raw, _, _ = generate_dataset(users, days, seed=seed)
    df = drop_truth(raw)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    if reset:
        for m in (RawEvent, UserWindow, AlertRecord, RecoveryRecord):
            await session.execute(delete(m))
        await session.commit()
    df["id"] = df["user_id"] + "|" + df["timestamp"].dt.strftime("%Y%m%dT%H%M%S")
    df["tile_id"] = [h3.latlng_to_cell(a, b, H3_RES) for a, b in zip(df["lat"], df["lon"])]
    df["noise"] = None
    cols = ["id", "timestamp", "user_id", "hr", "hrv", "spo2", "steps", "sleep", "lat", "lon", "tile_id", "ambient_temp", "humidity", "pm25", "pm10", "noise", "aqi"]
    df = df[cols].astype(object).where(df[cols].notna(), None)
    rows = df.to_dict("records")
    for r in rows:
        r["timestamp"] = r["timestamp"].to_pydatetime()
    for i in range(0, len(rows), 2000):
        await session.execute(insert(RawEvent), rows[i:i + 2000])
    await session.commit()
    summary = await run_analysis(session, with_association=True)
    return {"seeded_rows": len(rows), **summary}
