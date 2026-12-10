"""Health-risk interface for EvacuSense (INTERFACE CONTRACT ONLY - not an integration).

During an emergency, EvacuSense could prioritise people showing concerning physiological
patterns.  This module defines and produces the *payload* Envital+ would publish.  Nothing here
talks to EvacuSense, and ``priority_hint`` is a coarse ordering signal derived from alert tiers,
NOT a triage or medical decision.
"""
from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import Config, DISCLAIMER

SCHEMA_VERSION = "envital.health_risk.v0"
INTEGRATION_STATUS = "interface_contract_only"
PRIORITY_HINT = {"NONE": 0, "INFO": 0, "WATCH": 1, "ELEVATED": 2, "HIGH": 3}


def _indicators(a: Dict, cfg: Config) -> List[Dict]:
    ind = []
    m = a["metrics"]
    if (a.get("min_spo2") is not None and a["min_spo2"] < cfg.spo2_guard) or (m["spo2"]["z_raw"] or 0) >= 2.5:
        ind.append({"type": "persistently_low_spo2", "observed": m["spo2"]["observed"], "min_observed": a.get("min_spo2"),
                    "unit": "%", "expected": m["spo2"]["expected"]})
    if (m["hr"]["z_raw"] or 0) >= 2.5:
        ind.append({"type": "elevated_heart_rate_vs_baseline", "observed": m["hr"]["observed"], "expected": m["hr"]["expected"], "unit": "bpm"})
    if (m["lnhrv"]["z_raw"] or 0) >= 2.5:
        ind.append({"type": "reduced_hrv_vs_baseline", "observed": m["lnhrv"]["observed"], "expected": m["lnhrv"]["expected"], "unit": "ms"})
    return ind or [{"type": "multi_signal_deviation"}]


def build_health_risk_payload(alerts: pd.DataFrame, as_of: Optional[pd.Timestamp] = None, active_within_min: int = 60,
                              cfg: Optional[Config] = None) -> Dict:
    """Latest actionable alert per user that is still active (ended within ``active_within_min`` of ``as_of``)."""
    cfg = cfg or Config()
    people: List[Dict] = []
    if alerts is not None and len(alerts):
        act = alerts[alerts["kind"] == "physiological_deviation"]
        as_of = as_of or act["end"].max()
        for uid, g in act.groupby("user_id"):
            g = g[g["end"] >= as_of - pd.Timedelta(minutes=active_within_min)]
            if g.empty:
                continue
            a = g.sort_values(["tier", "end"], key=lambda s: s.map(PRIORITY_HINT) if s.name == "tier" else s).iloc[-1].to_dict()
            people.append({
                "user_id": uid,
                "risk_tier": a["tier"],
                "priority_hint": PRIORITY_HINT[a["tier"]],
                "persisted_minutes": int(a["duration_min"]),
                "confidence": a["confidence"]["label"],
                "confidence_score": a["confidence"]["score"],
                "indicators": _indicators(a, cfg),
                "last_known_location": {"lat": a.get("lat"), "lon": a.get("lon"), "h3_res8": a.get("tile_id")},
                "alert_start": pd.Timestamp(a["start"]).isoformat(),
                "alert_end": pd.Timestamp(a["end"]).isoformat(),
            })
        people.sort(key=lambda p: (-p["priority_hint"], -p["persisted_minutes"]))
    return {
        "schema_version": SCHEMA_VERSION,
        "integration_status": INTEGRATION_STATUS,
        "as_of": pd.Timestamp(as_of).isoformat() if as_of is not None else None,
        "people": people,
        "notes": [
            "priority_hint is an ordering aid derived from alert tiers (0 none/info, 1 watch, 2 elevated, 3 high); it is not a triage decision.",
            "Indicators describe unusual readings relative to the person's own baseline; they are not diagnoses.",
        ],
        "disclaimer": DISCLAIMER,
    }


REQUIRED_KEYS = {"schema_version", "integration_status", "as_of", "people", "disclaimer"}


def validate_payload(p: Dict) -> bool:
    if not REQUIRED_KEYS <= set(p):
        return False
    for person in p["people"]:
        if not {"user_id", "risk_tier", "priority_hint", "indicators", "last_known_location"} <= set(person):
            return False
        if person["risk_tier"] not in PRIORITY_HINT:
            return False
    return True
