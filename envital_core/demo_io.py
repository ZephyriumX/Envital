"""Save / load a pipeline result as a small on-disk snapshot (used for instant dashboard start-up)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

import numpy as np
import pandas as pd

KEEP = ["user_id", "window_start", "window_end", "phase", "day_index", "local_date", "state", "valid", "coverage", "hr_mean",
        "lnhrv_mean", "hrv_mean", "spo2_mean", "steps_sum", "ambient_temp_mean", "humidity_mean", "pm25_mean", "aqi_mean",
        "lat_mean", "lon_mean", "tile_id", "exp_hr", "sig_hr", "exp_lnhrv", "sig_lnhrv", "exp_spo2", "sig_spo2", "S", "S_raw",
        "ctx_fraction", "p_if", "flag", "guard", "alert_tier"]


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (pd.Timestamp,)):
        return o.isoformat()
    if hasattr(o, "isoformat"):
        return o.isoformat()
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        return None if (np.isnan(o) or np.isinf(o)) else float(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


@dataclass
class Snapshot:
    windows: pd.DataFrame
    alerts: pd.DataFrame
    recovery: pd.DataFrame
    association: Optional[Dict]
    events: pd.DataFrame
    meta: Dict = field(default_factory=dict)


def save_snapshot(path: str, res, events: pd.DataFrame, meta: Dict) -> None:
    d = Path(path)
    d.mkdir(parents=True, exist_ok=True)
    res.windows[[c for c in KEEP if c in res.windows.columns]].to_csv(d / "windows.csv.gz", index=False)
    (d / "alerts.json").write_text(json.dumps(_clean(res.alerts.to_dict("records")), ensure_ascii=False))
    (d / "recovery.json").write_text(json.dumps(_clean(res.recovery.to_dict("records")), ensure_ascii=False))
    if res.association is not None:
        a = {"table": res.association["table"].to_dict("records"), "notes": res.association["notes"], "caveat": res.association["caveat"]}
        (d / "association.json").write_text(json.dumps(_clean(a), ensure_ascii=False))
    events.to_csv(d / "events.csv", index=False)
    (d / "meta.json").write_text(json.dumps(_clean(meta), indent=2))


def load_snapshot(path: str) -> Snapshot:
    d = Path(path)
    w = pd.read_csv(d / "windows.csv.gz", parse_dates=["window_start", "window_end"])
    for c in ("window_start", "window_end"):
        w[c] = pd.to_datetime(w[c], utc=True)
    for c in ("valid", "flag", "guard"):
        if c in w:
            w[c] = w[c].astype(bool)
    alerts = pd.DataFrame(json.loads((d / "alerts.json").read_text()))
    for c in ("start", "end", "opened_at"):
        if c in alerts:
            alerts[c] = pd.to_datetime(alerts[c], utc=True)
    rec = pd.DataFrame(json.loads((d / "recovery.json").read_text()))
    assoc = None
    if (d / "association.json").exists():
        assoc = json.loads((d / "association.json").read_text())
        assoc["table"] = pd.DataFrame(assoc["table"])
    ev = pd.read_csv(d / "events.csv")
    for c in ("start_ts", "end_ts"):
        if c in ev:
            ev[c] = pd.to_datetime(ev[c], utc=True)
    meta = json.loads((d / "meta.json").read_text())
    return Snapshot(w, alerts, rec, assoc, ev, meta)
