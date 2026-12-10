"""Where the dashboard's data comes from: the bundled demo snapshot or the live API (signed in)."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

import numpy as np
import pandas as pd
import streamlit as st

from envital_core.demo_io import load_snapshot
from envital_core.evacusense import build_health_risk_payload
from envital_core.geo import tiles_geojson
from envital_core.regions import region_profile

from dashboard.theme import TIER_RANK

INV_RANK = {v: k for k, v in TIER_RANK.items()}


def _tier_filter(df: pd.DataFrame, min_tier: str, include_info: bool) -> pd.DataFrame:
    keep = df["tier"].map(TIER_RANK) >= TIER_RANK[min_tier]
    if include_info:
        keep |= df["tier"] == "INFO"
    return df[keep]


class SnapshotSource:
    """Pre-computed demo (synthetic, labelled). Everyone in it is made up, so every view is open."""
    name = "Demo snapshot (synthetic data)"
    is_admin = True
    live = False

    def __init__(self, path: Path):
        self.s = load_snapshot(str(path))
        self.w = self.s.windows
        rank = self.w["alert_tier"].map(TIER_RANK).fillna(0).astype(int)
        self._region_frame = pd.DataFrame({
            "user_id": self.w["user_id"], "window_start": self.w["window_start"], "tier_rank": rank,
            "hr_mean": self.w["hr_mean"], "hrv_mean": self.w["hrv_mean"], "spo2_mean": self.w["spo2_mean"],
            "pm25_mean": self.w["pm25_mean"], "ambient_temp_mean": self.w["ambient_temp_mean"], "score": self.w["S"],
            "state": self.w["state"], "tile_id": self.w["tile_id"]})

    def users(self) -> List[str]:
        return sorted(self.w["user_id"].unique())

    def kpis(self) -> Dict:
        a = self.s.alerts
        return {"users": len(self.users()), "windows": len(self.w),
                "actionable": int((a["kind"] == "physiological_deviation").sum()),
                "info": int((a["kind"] == "context_associated_shift").sum()),
                "high": int((a["tier"] == "HIGH").sum()),
                "days": int(self.w["local_date"].nunique())}

    def heatmap(self) -> Dict:
        return tiles_geojson(self.w)

    def region(self, tile_id: str) -> Optional[Dict]:
        f = self._region_frame
        tile = f[f["tile_id"] == tile_id]
        if tile.empty:
            return None
        return region_profile(tile, f, tile_id)

    def alerts(self, user: Optional[str] = None, min_tier: str = "WATCH", include_info: bool = True) -> pd.DataFrame:
        a = self.s.alerts.copy()
        if user:
            a = a[a["user_id"] == user]
        a = _tier_filter(a, min_tier, include_info).sort_values("start", ascending=False)
        a["headline"] = a["explanation"].map(lambda x: x["headline"])
        a["confidence_label"] = a["confidence"].map(lambda c: c["label"])
        return a

    def alert_detail(self, alert_id: str) -> Dict:
        return self.s.alerts[self.s.alerts["alert_id"] == alert_id].iloc[0].to_dict()

    def timeline(self, user: str, start, end) -> pd.DataFrame:
        w = self.w[(self.w["user_id"] == user) & (self.w["window_start"] >= start) & (self.w["window_start"] <= end)]
        return w.rename(columns={"window_start": "t", "hr_mean": "hr", "spo2_mean": "spo2", "ambient_temp_mean": "temp",
                                 "pm25_mean": "pm25", "lat_mean": "lat", "lon_mean": "lon"}).assign(
            hrv=lambda d: np.exp(d["lnhrv_mean"]),
            exp_hrv=lambda d: np.exp(d["exp_lnhrv"]),
            tier_rank=lambda d: d["alert_tier"].map(TIER_RANK).fillna(0).astype(int))

    def span(self, user: str):
        w = self.w[self.w["user_id"] == user]
        return w["window_start"].min(), w["window_start"].max()

    def recovery(self, user: str) -> pd.DataFrame:
        r = self.s.recovery
        return r[r["user_id"] == user].copy()

    def association(self) -> Optional[Dict]:
        return self.s.association

    def evacusense(self) -> Dict:
        a = self.s.alerts
        asof = self.w["window_end"].max()
        return build_health_risk_payload(a, as_of=asof, active_within_min=int(st.session_state.get("active_win", 120)))

    def events(self, user: str) -> pd.DataFrame:
        e = self.s.events
        return e[e["user_id"] == user]


class ApiSource:
    """Live backend, signed in. Regular users only ever see their own data and privacy-safe city tiles."""
    name = "Live API"
    live = True

    def __init__(self, base: str, token: str):
        import requests
        self.r, self.base = requests, base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}
        self.me = self._get("/auth/me")
        self.is_admin = bool(self.me.get("is_admin"))

    def _get(self, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        resp = self.r.get(f"{self.base}{path}", params=params, headers=self.headers, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def _get_or_none(self, path, **params):
        try:
            return self._get(path, **params)
        except self.r.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def users(self):
        if not self.is_admin:
            return [self.me["id"]]
        return [u["user_id"] for u in self._get("/users")["users"]]

    def kpis(self):
        a = self._get("/alerts", min_tier="INFO", limit=2000)["alerts"]
        return {"users": len(self.users()), "windows": None,
                "actionable": sum(x["kind"] == "physiological_deviation" for x in a),
                "info": sum(x["kind"] != "physiological_deviation" for x in a),
                "high": sum(x["tier"] == "HIGH" for x in a), "days": None}

    def heatmap(self):
        return self._get("/city_heatmap", hours=24 * 14)

    def region(self, tile_id: str) -> Optional[Dict]:
        return self._get_or_none(f"/regions/{quote(tile_id, safe='')}", hours=24 * 14)

    def alerts(self, user=None, min_tier="WATCH", include_info=True):
        a = self._get("/alerts", user_id=user, min_tier="INFO" if include_info else min_tier, limit=2000)["alerts"]
        df = pd.DataFrame(a)
        if df.empty:
            return df
        df["start"] = pd.to_datetime(df["start"], utc=True)
        df["end"] = pd.to_datetime(df["end"], utc=True)
        df["confidence_label"] = df["confidence"].map(lambda c: c["label"])
        return _tier_filter(df, min_tier, include_info)

    def alert_detail(self, alert_id):
        d = self._get(f"/alerts/{quote(alert_id, safe='')}")
        d["explanation"] = d.get("explanation") or {}
        d.setdefault("ctx_fraction", d.get("context_explained_fraction") or 0.0)   # API name -> snapshot name
        d["confidence"].setdefault("factors", {})
        for k in ("start", "end"):
            d[k] = pd.Timestamp(d[k])
        return d

    def span(self, user):
        w = (self._get_or_none(f"/users/{user}/timeline", hours=720) or {}).get("windows")
        if not w:
            return None             # signed-in user has no analysed data yet
        t = pd.to_datetime([x["t"] for x in w], utc=True)
        return t.min(), t.max()

    def timeline(self, user, start, end):
        d = pd.DataFrame(self._get(f"/users/{user}/timeline", hours=720)["windows"])
        if d.empty:
            return d
        d["t"] = pd.to_datetime(d["t"], utc=True)
        d = d[(d["t"] >= start) & (d["t"] <= end)].copy()
        d["exp_hr"] = d["expected_hr"]
        d["S"] = d["score"]
        d["tier_rank"] = d["tier_rank"].fillna(0).astype(int)
        d["alert_tier"] = d["tier_rank"].map(INV_RANK)
        return d

    def recovery(self, user):
        return pd.DataFrame((self._get_or_none(f"/users/{user}/recovery") or {}).get("nights", []))

    def association(self):
        try:
            a = self._get("/analysis/environment")
            a["table"] = pd.DataFrame(a["table"])
            return a
        except Exception:
            return None

    def evacusense(self):
        if not self.is_admin:
            return {"integration_status": "interface_contract_only", "note": "This view is for administrators.", "people": []}
        return self._get("/evacusense/health_risk", active_within_min=int(st.session_state.get("active_win", 120)))

    def events(self, user):
        return pd.DataFrame()
