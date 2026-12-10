"""HTTP API for Envital+.

Ingest      POST /ingest_event, POST /ingest_batch
Analysis    POST /analyze, GET /alerts, GET /alerts/{id}, GET /users, GET /users/{id}/status|timeline|recovery
Geo         GET /points, GET /city_heatmap, GET /regions/{tile_id}, GET /clusters
Research    GET /analysis/environment, GET /config
Interop     GET /evacusense/health_risk   (interface contract only; not integrated)
Demo        POST /demo/seed               (generate labelled synthetic data into the DB)

Access: every data endpoint needs a signed-in user (Bearer JWT). Ingest also accepts a device key
(X-API-Key). Users see only their own data; ``/users/me/...`` is the caller. Admins see everything.
Aggregated geo views hide tiles/clusters with fewer than MIN_TILE_USERS distinct users for non-admins.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import h3
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import case, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import cache
from backend.analysis import as_utc, run_analysis
from backend.database import get_session
from backend.models import Account, AlertRecord, AnalysisResult, RawEvent, RecoveryRecord, UserWindow
from backend.ratelimit import ANALYZE_LIMIT, INGEST_LIMIT, limiter
from backend.security import admin_account, current_account, ingest_account, resolve_user_id
from backend.settings import settings
from envital_core import Config, DISCLAIMER
from envital_core.alerts import TIER_ORDER
from envital_core.evacusense import build_health_risk_payload
from envital_core.regions import coarsen, region_profile

logger = logging.getLogger("envital.api")
router = APIRouter()
H3_RES = 8


# ------------------------------------------------------------------ schemas
class IngestEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    id: Optional[str] = Field(None, max_length=128)
    timestamp: str = Field(..., max_length=64)
    user_id: Optional[str] = Field(None, max_length=64, description="Defaults to the caller. Only admins may set another user.")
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


def _row(e: IngestEvent, acc: Account) -> Dict[str, Any]:
    if not (-90 <= e.lat <= 90 and -180 <= e.lon <= 180):
        raise HTTPException(status_code=422, detail="lat/lon out of range")
    uid = resolve_user_id(e.user_id, acc)
    ts = _parse_ts(e.timestamp)
    return {
        # ids are namespaced by user so one user's ids can never collide with (and suppress) another's
        "id": f"{uid}|{e.id}" if e.id else f"{uid}|{ts.strftime('%Y%m%dT%H%M%S')}",
        "timestamp": ts, "user_id": uid, "hr": e.hr, "hrv": e.hrv, "spo2": e.spo2, "steps": e.steps,
        "sleep": e.sleep, "lat": e.lat, "lon": e.lon, "tile_id": h3.latlng_to_cell(e.lat, e.lon, H3_RES),
        "ambient_temp": e.ambient_temp, "humidity": e.humidity, "pm25": e.pm25, "pm10": e.pm10,
        "noise": e.noise, "aqi": e.aqi,
    }


# ------------------------------------------------------------------ ingest
@router.post("/ingest_event", status_code=status.HTTP_201_CREATED, tags=["ingest"])
@limiter.limit(INGEST_LIMIT)
async def ingest_event(request: Request, event: IngestEvent, acc: Account = Depends(ingest_account),
                       session: AsyncSession = Depends(get_session)):
    row = _row(event, acc)
    exists = await session.scalar(select(RawEvent.id).where(RawEvent.id == row["id"]))
    if exists:
        return {"status": "duplicate_ignored", "id": row["id"]}
    await session.execute(insert(RawEvent), [row])
    await session.commit()
    return {"status": "ok", "id": row["id"]}


@router.post("/ingest_batch", status_code=status.HTTP_201_CREATED, tags=["ingest"])
@limiter.limit(INGEST_LIMIT)
async def ingest_batch(request: Request, batch: IngestBatch, acc: Account = Depends(ingest_account),
                       session: AsyncSession = Depends(get_session)):
    rows = [_row(e, acc) for e in batch.events]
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
@limiter.limit(ANALYZE_LIMIT)
async def analyze(request: Request, user_id: Optional[str] = None, association: bool = True,
                  acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    """(Re)compute windows, baselines, alerts and recovery from the stored raw events.

    Users analyse their own data. Only an admin can analyse everyone (``user_id`` omitted) and refresh the
    population-level environment association."""
    if acc.is_admin and not user_id:
        out = await run_analysis(session, user_id=None, with_association=association)
    else:
        out = await run_analysis(session, user_id=resolve_user_id(user_id, acc), with_association=False)
    cache.clear()
    return out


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
                      limit: int = Query(200, ge=1, le=2000), acc: Account = Depends(current_account),
                      session: AsyncSession = Depends(get_session)):
    """Your alerts. Admins see all alerts unless ``user_id`` is given."""
    stmt = select(AlertRecord)
    if user_id or not acc.is_admin:
        stmt = stmt.where(AlertRecord.user_id == resolve_user_id(user_id, acc))
    if kind:
        stmt = stmt.where(AlertRecord.kind == kind)
    tiers = [t for t, r in TIER_ORDER.items() if r >= TIER_ORDER[min_tier]]
    stmt = stmt.where(AlertRecord.tier.in_(tiers)).order_by(AlertRecord.start.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return {"count": len(rows), "alerts": [_alert_dict(a) for a in rows], "disclaimer": DISCLAIMER}


@router.get("/alerts/{alert_id:path}", tags=["alerts"])
async def get_alert(alert_id: str, acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    a = await session.get(AlertRecord, alert_id)
    if not a or (a.user_id != acc.id and not acc.is_admin):   # 404, not 403: don't reveal other users' alert ids
        raise HTTPException(status_code=404, detail="alert not found")
    return _alert_dict(a, full=True)


async def _as_of(session: AsyncSession) -> Optional[datetime]:
    v = await session.scalar(select(func.max(UserWindow.window_end)))
    return as_utc(v) if v else None


@router.get("/users", tags=["users"])
async def list_users(acc: Account = Depends(admin_account), session: AsyncSession = Depends(get_session)):
    """Admin only: every user with stored windows."""
    return await cache.cached(("users",), lambda: _list_users(session))


async def _list_users(session: AsyncSession) -> Dict[str, Any]:
    as_of = await _as_of(session)
    rows = (await session.execute(
        select(UserWindow.user_id, func.count(), func.max(UserWindow.window_end), func.max(UserWindow.tier_rank))
        .group_by(UserWindow.user_id).order_by(UserWindow.user_id))).all()
    inv = {v: k for k, v in TIER_ORDER.items()}
    return {"as_of": as_of.isoformat() if as_of else None,
            "users": [{"user_id": u, "windows": n, "last_window_end": as_utc(e).isoformat(), "peak_tier": inv.get(t or 0, "NONE")}
                      for u, n, e, t in rows]}


@router.get("/users/{user_id}/status", tags=["users"])
async def user_status(user_id: str, active_within_min: int = Query(60, ge=1, le=1440),
                      acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    user_id = resolve_user_id(user_id, acc)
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
async def user_timeline(user_id: str, hours: int = Query(48, ge=1, le=720), acc: Account = Depends(current_account),
                        session: AsyncSession = Depends(get_session)):
    user_id = resolve_user_id(user_id, acc)
    end = await session.scalar(select(func.max(UserWindow.window_end)).where(UserWindow.user_id == user_id))
    if not end:
        raise HTTPException(status_code=404, detail="no data for user")
    start = as_utc(end) - timedelta(hours=hours)
    W = UserWindow
    rows = (await session.execute(select(W.window_start, W.hr_mean, W.hrv_mean, W.spo2_mean, W.baseline_hr_hour, W.anomaly_score,
                                         W.tier_rank, W.ambient_temp_mean, W.pm25_mean, W.steps_sum, W.anomaly_flags, W.lat_mean, W.lon_mean)
                                  .where(W.user_id == user_id, W.window_start >= start).order_by(W.window_start))).all()
    return {"user_id": user_id, "windows": [{
        "t": as_utc(r.window_start).isoformat(), "hr": r.hr_mean, "hrv": r.hrv_mean, "spo2": r.spo2_mean,
        "expected_hr": r.baseline_hr_hour, "score": r.anomaly_score, "tier_rank": r.tier_rank,
        "temp": r.ambient_temp_mean, "pm25": r.pm25_mean, "steps": r.steps_sum,
        "state": (r.anomaly_flags or {}).get("state"), "lat": r.lat_mean, "lon": r.lon_mean} for r in rows]}


@router.get("/users/{user_id}/recovery", tags=["users"])
async def user_recovery(user_id: str, acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    user_id = resolve_user_id(user_id, acc)
    rows = (await session.execute(select(RecoveryRecord).where(RecoveryRecord.user_id == user_id)
                                  .order_by(RecoveryRecord.night_of))).scalars().all()
    return {"user_id": user_id, "nights": [{"night_of": r.night_of, "status": r.status, "score": r.score,
                                            "label": r.label, **(r.details or {})} for r in rows]}


# ------------------------------------------------------------------ geo
@router.get("/points", tags=["geo"])
async def points(bbox: Optional[str] = Query(None, description="min_lon,min_lat,max_lon,max_lat"),
                 min_tier: int = Query(0, ge=0, le=4), limit: int = Query(1000, ge=1, le=5000),
                 acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    """Individual window locations: your own, or everyone's for an admin."""
    W = UserWindow
    stmt = select(W.id, W.user_id, W.lat_mean, W.lon_mean, W.hr_mean, W.spo2_mean, W.anomaly_score, W.tier_rank, W.window_start) \
        .where(W.lat_mean.isnot(None), W.lon_mean.isnot(None), W.tier_rank >= min_tier)
    if not acc.is_admin:
        stmt = stmt.where(UserWindow.user_id == acc.id)
    if bbox:
        try:
            a, b, c, d = [float(x) for x in bbox.split(",")]
        except Exception:
            raise HTTPException(status_code=400, detail="bbox must be min_lon,min_lat,max_lon,max_lat")
        stmt = stmt.where(UserWindow.lon_mean.between(a, c), UserWindow.lat_mean.between(b, d))
    rows = (await session.execute(stmt.order_by(W.window_start.desc()).limit(limit))).all()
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


# Non-admins get fixed time buckets and coarsened numbers, so comparing nearby ranges can't isolate one person.
PUBLIC_HEATMAP_HOURS = (24, 24 * 7, 24 * 14, 24 * 30)


def _coarse(v: Optional[float], step: float) -> Optional[float]:
    return None if v is None else round(round(v / step) * step, 2)


@router.get("/city_heatmap", tags=["geo"])
async def city_heatmap(hours: int = Query(24 * 14, ge=1, le=24 * 60), limit: int = Query(1000, ge=1, le=10000),
                       acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    """H3 tiles with mean vitals, mean deviation score and the highest alert tier seen in the period.

    Non-admins only see tiles with at least MIN_TILE_USERS distinct users (k-anonymity), get ``hours``
    snapped to a fixed bucket (1, 7, 14 or 30 days) and coarsened values."""
    if not acc.is_admin:
        hours = min(PUBLIC_HEATMAP_HOURS, key=lambda b: abs(b - hours))
    return await cache.cached(("heatmap", acc.is_admin, hours, limit), lambda: _heatmap(session, acc.is_admin, hours, limit))


async def _heatmap(session: AsyncSession, is_admin: bool, hours: int, limit: int) -> Dict[str, Any]:
    end = await _as_of(session)
    if end is None:
        return {"type": "FeatureCollection", "features": []}
    start = end - timedelta(hours=hours)
    stmt = (select(UserWindow.tile_id, func.count(), func.count(func.distinct(UserWindow.user_id)), func.avg(UserWindow.hr_mean),
                   func.avg(UserWindow.spo2_mean), func.avg(UserWindow.anomaly_score), func.max(UserWindow.tier_rank),
                   func.avg(UserWindow.pm25_mean), func.avg(UserWindow.ambient_temp_mean),
                   func.avg(case((UserWindow.tier_rank >= 2, 1.0), else_=0.0)), func.avg(UserWindow.hrv_mean))
            .where(UserWindow.tile_id.isnot(None), UserWindow.window_start >= start).group_by(UserWindow.tile_id))
    if not is_admin:
        stmt = stmt.having(func.count(func.distinct(UserWindow.user_id)) >= settings.min_tile_users)
    stmt = stmt.limit(limit)
    inv = {v: k for k, v in TIER_ORDER.items()}
    feats = []
    for tile, n, users, hr, spo2, score, tier, pm, temp, flagged, hrv in (await session.execute(stmt)).all():
        try:
            geom = tile_polygon(tile)
        except Exception:
            logger.warning("bad tile id %s", tile)
            continue
        if not is_admin:
            n, hr, spo2, score = _coarse(n, 10), _coarse(hr, 2), _coarse(spo2, 0.5), _coarse(score, 0.25)
            pm, temp, flagged, hrv = _coarse(pm, 5), _coarse(temp, 1), _coarse(flagged, 0.02), _coarse(hrv, 1)
        lat, lon = h3.cell_to_latlng(tile)
        feats.append({"type": "Feature", "geometry": geom, "properties": {
            "h3_index": tile, "resolution": H3_RES, "count": n, "users": users, "avg_hr": hr, "avg_spo2": spo2,
            "avg_deviation_score": score, "max_tier": inv.get(tier or 0, "NONE"), "max_tier_rank": tier or 0,
            "avg_pm25": pm, "avg_temp": temp, "flagged_share": flagged, "avg_hrv": hrv,
            "lat": round(lat, 5), "lon": round(lon, 5)}})
    return {"type": "FeatureCollection", "features": feats}


@router.get("/regions/{tile_id}", tags=["geo"])
async def region_detail(tile_id: str, hours: int = Query(24 * 14, ge=1, le=24 * 60),
                        acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    """One H3 tile compared with the whole city: alert rate, vitals, air and heat, hour-of-day profile.

    Same privacy rules as the heatmap: non-admins need MIN_TILE_USERS distinct people in the tile, get fixed
    time buckets and coarsened values."""
    if not h3.is_valid_cell(tile_id):
        raise HTTPException(status_code=422, detail="tile_id must be an H3 cell")
    if not acc.is_admin:
        hours = min(PUBLIC_HEATMAP_HOURS, key=lambda b: abs(b - hours))
    out = await cache.cached(("region", acc.is_admin, tile_id, hours), lambda: _region(session, acc.is_admin, tile_id, hours))
    if out is None:
        raise HTTPException(status_code=404, detail="not enough data in this area")
    return out


async def _region(session: AsyncSession, is_admin: bool, tile_id: str, hours: int):
    end = await _as_of(session)
    if end is None:
        return None
    W = UserWindow
    cols = [W.user_id, W.window_start, W.tier_rank, W.hr_mean, W.hrv_mean, W.spo2_mean, W.pm25_mean,
            W.ambient_temp_mean, W.anomaly_score.label("score"), W.tile_id]
    rows = (await session.execute(select(*cols).where(W.window_start >= end - timedelta(hours=hours),
                                                      W.tile_id.isnot(None)))).all()
    city = pd.DataFrame(rows, columns=[c.key for c in cols])
    tile = city[city["tile_id"] == tile_id]
    if tile.empty or (not is_admin and tile["user_id"].nunique() < settings.min_tile_users):
        return None
    prof = region_profile(tile, city, tile_id)
    return prof if is_admin else coarsen(prof)


# ------------------------------------------------------------------ research / interop
@router.get("/analysis/environment", tags=["research"])
async def environment_analysis(acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    value = await cache.cached(("association",), lambda: _association(session))
    if value is None:
        raise HTTPException(status_code=404, detail="run POST /analyze first")
    return value


async def _association(session: AsyncSession):
    row = await session.get(AnalysisResult, "association")
    return row.value if row else None


@router.get("/config", tags=["research"])
async def get_config():
    return {"config": Config().to_dict(), "disclaimer": DISCLAIMER}


@router.get("/evacusense/health_risk", tags=["interop"])
async def evacusense_health_risk(active_within_min: int = Query(60, ge=1, le=1440), acc: Account = Depends(admin_account),
                                 session: AsyncSession = Depends(get_session)):
    """Admin only. Payload EvacuSense could consume. INTERFACE CONTRACT ONLY - no integration exists."""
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
                    reset: bool = True, acc: Account = Depends(admin_account), session: AsyncSession = Depends(get_session)):
    """Admin only. Generate labelled synthetic data (users ``user_1..N``) and analyse it.

    ``reset`` deletes only the synthetic ``user_*`` rows, never real accounts' data."""
    if not settings.demo_seed_enabled:
        raise HTTPException(status_code=403, detail="demo seeding disabled")
    from sqlalchemy import delete
    from envital_core.simulator import generate_dataset, drop_truth
    raw, _, _ = generate_dataset(users, days, seed=seed)
    df = drop_truth(raw)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    if reset:
        for m in (RawEvent, UserWindow, AlertRecord, RecoveryRecord):
            await session.execute(delete(m).where(m.user_id.like("user\\_%", escape="\\")))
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
    cache.clear()
    return {"seeded_rows": len(rows), **summary}
