"""Service layer: raw events in the DB -> Envital+ pipeline -> windows / alerts / recovery in the DB."""
from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import AlertRecord, AnalysisResult, RawEvent, RecoveryRecord, UserWindow
from envital_core import Config
from envital_core.alerts import TIER_ORDER
from envital_core.pipeline import PipelineResult, run_pipeline

RAW_COLS = ["id", "timestamp", "user_id", "hr", "hrv", "spo2", "steps", "sleep", "lat", "lon", "ambient_temp",
            "humidity", "pm25", "pm10", "aqi"]
CHUNK = 2000


def as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def jsonable(x: Any) -> Any:
    """Recursively convert numpy / pandas / NaN values to JSON-safe Python."""
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, (pd.Timestamp, datetime)):
        return pd.Timestamp(x).isoformat()
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        return None if (math.isnan(x) or math.isinf(x)) else float(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    return x


def _nan_to_none(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v.item() if hasattr(v, "item") else v


async def load_raw_df(session: AsyncSession, user_id: Optional[str] = None) -> pd.DataFrame:
    cols = [getattr(RawEvent, c) for c in RAW_COLS]
    stmt = select(*cols)
    if user_id:
        stmt = stmt.where(RawEvent.user_id == user_id)
    res = await session.execute(stmt.order_by(RawEvent.user_id, RawEvent.timestamp))
    df = pd.DataFrame(res.all(), columns=RAW_COLS)
    if not df.empty:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    return df


def _window_rows(res: PipelineResult) -> List[Dict]:
    w = res.windows
    rank = w["alert_tier"].map(TIER_ORDER).fillna(0).astype(int)
    rows = []
    for r, tr in zip(w.itertuples(index=False), rank):
        ws = pd.Timestamp(r.window_start).to_pydatetime()
        rows.append({
            "id": f"{r.user_id}|{pd.Timestamp(r.window_start).strftime('%Y%m%dT%H%M')}",
            "user_id": r.user_id,
            "window_start": ws,
            "window_end": pd.Timestamp(r.window_end).to_pydatetime(),
            "hr_mean": _nan_to_none(r.hr_mean), "hr_std": _nan_to_none(r.hr_std),
            "hrv_mean": _nan_to_none(r.hrv_mean),
            "spo2_mean": _nan_to_none(r.spo2_mean), "spo2_min": _nan_to_none(r.spo2_min),
            "steps_sum": None if pd.isna(r.steps_sum) else int(r.steps_sum),
            "lat_mean": _nan_to_none(r.lat_mean), "lon_mean": _nan_to_none(r.lon_mean),
            "tile_id": r.tile_id if isinstance(r.tile_id, str) else None,
            "ambient_temp_mean": _nan_to_none(r.ambient_temp_mean), "humidity_mean": _nan_to_none(r.humidity_mean),
            "pm25_mean": _nan_to_none(r.pm25_mean), "aqi_mean": _nan_to_none(r.aqi_mean),
            "heat_index_mean": _nan_to_none(r.heat_index_mean),
            "baseline_hr_hour": _nan_to_none(r.exp_hr),
            "baseline_spo2": _nan_to_none(r.exp_spo2),
            "anomaly_score": _nan_to_none(r.S),
            "anomaly_flags": {"flag": bool(r.flag), "guard": bool(r.guard), "valid": bool(r.valid), "state": r.state,
                              "phase": r.phase},
            "tier_rank": int(tr),
            "meta": {"coverage": _nan_to_none(r.coverage), "ctx_fraction": _nan_to_none(r.ctx_fraction),
                     "p_if": _nan_to_none(r.p_if), "S_raw": _nan_to_none(r.S_raw)},
        })
    return rows


def _alert_rows(res: PipelineResult) -> List[Dict]:
    rows = []
    for a in res.alerts.to_dict("records"):
        rows.append({
            "alert_id": a["alert_id"], "user_id": a["user_id"], "kind": a["kind"], "tier": a["tier"],
            "tier_at_open": a["tier_at_open"],
            "start": pd.Timestamp(a["start"]).to_pydatetime(), "end": pd.Timestamp(a["end"]).to_pydatetime(),
            "opened_at": pd.Timestamp(a["opened_at"]).to_pydatetime(),
            "duration_min": int(a["duration_min"]), "n_flagged": int(a["n_flagged"]),
            "s_median": float(a["S_median"]), "ctx_fraction": float(a["ctx_fraction"]),
            "confidence_score": float(a["confidence"]["score"]), "confidence_label": a["confidence"]["label"],
            "guardrail": bool(a["guardrail"]), "min_spo2": _nan_to_none(a["min_spo2"]),
            "lat": _nan_to_none(a["lat"]), "lon": _nan_to_none(a["lon"]),
            "tile_id": a["tile_id"] if isinstance(a["tile_id"], str) else None,
            "details": jsonable({"metrics": a["metrics"], "env": a["env"], "state_mix": a["state_mix"],
                                 "confidence": a["confidence"], "explanation": a["explanation"],
                                 "n_windows": a["n_windows"], "S_max": a["S_max"]}),
        })
    return rows


def _recovery_rows(res: PipelineResult) -> List[Dict]:
    if res.recovery is None or res.recovery.empty:
        return []
    rows = []
    for r in res.recovery.to_dict("records"):
        rows.append({
            "id": f"{r['user_id']}|{r['night_of']}", "user_id": r["user_id"], "night_of": str(r["night_of"]),
            "status": r["status"], "score": _nan_to_none(r["score"]), "label": r["label"] if isinstance(r["label"], str) else None,
            "details": jsonable({"components": r["components"], "drivers": r["drivers"],
                                 "env_note": r["env_note"] if isinstance(r["env_note"], str) else None,
                                 "wake_date": r["wake_date"]}),
        })
    return rows


async def _bulk(session: AsyncSession, model, rows: List[Dict]) -> None:
    for i in range(0, len(rows), CHUNK):
        await session.execute(insert(model), rows[i:i + CHUNK])


async def run_analysis(session: AsyncSession, user_id: Optional[str] = None, cfg: Optional[Config] = None,
                       with_association: bool = True) -> Dict:
    cfg = cfg or Config()
    raw = await load_raw_df(session, user_id)
    if raw.empty:
        return {"status": "no_data", "users": 0}
    res: PipelineResult = await asyncio.to_thread(run_pipeline, raw, cfg, with_association, True)
    users = sorted(raw["user_id"].unique().tolist())
    for model in (UserWindow, AlertRecord, RecoveryRecord):
        await session.execute(delete(model).where(model.user_id.in_(users)))
    wrows, arows, rrows = _window_rows(res), _alert_rows(res), _recovery_rows(res)
    await _bulk(session, UserWindow, wrows)
    if arows:
        await _bulk(session, AlertRecord, arows)
    if rrows:
        await _bulk(session, RecoveryRecord, rrows)
    summary = {
        "status": "ok", "users": len(users), "raw_events": int(len(raw)), "windows": len(wrows),
        "alerts_actionable": int((res.alerts["kind"] == "physiological_deviation").sum()) if len(res.alerts) else 0,
        "alerts_info": int((res.alerts["kind"] == "context_associated_shift").sum()) if len(res.alerts) else 0,
        "as_of": raw["timestamp"].max().isoformat(),
    }
    if user_id is not None:          # a single user's re-analysis never touches population-level results
        await session.commit()
        return summary
    stale = ["last_run"] + (["association"] if res.association is not None else [])
    await session.execute(delete(AnalysisResult).where(AnalysisResult.key.in_(stale)))
    await session.execute(insert(AnalysisResult), [{"key": "last_run", "value": jsonable(summary)}])
    if res.association is not None:
        await session.execute(insert(AnalysisResult), [{"key": "association", "value": jsonable({
            "table": res.association["table"].to_dict("records"), "notes": res.association["notes"],
            "caveat": res.association["caveat"]})}])
    await session.commit()
    return summary
