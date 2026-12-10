"""Envital+ dashboard (Streamlit).

Runs in two modes:
  * Demo snapshot (default): loads the pre-computed synthetic demo in ``data/demo`` - instant, no backend needed.
  * Live API: set ENVITAL_API_URL (or type it in the sidebar) to read from a running Envital+ backend.

RESEARCH PROTOTYPE - NOT A MEDICAL DEVICE.  Alerts describe unusual patterns relative to a person's own
baseline and context; they are not diagnoses.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pydeck as pdk
import streamlit as st
from plotly.subplots import make_subplots

from envital_core import DISCLAIMER
from envital_core.demo_io import load_snapshot
from envital_core.geo import tiles_geojson
from envital_core.evacusense import build_health_risk_payload

TIER_COLOR = {"NONE": "#9aa5b1", "INFO": "#5b9bd5", "WATCH": "#e6b422", "ELEVATED": "#ee8a3a", "HIGH": "#d1495b"}
TIER_RGBA = {k: [int(v[i:i + 2], 16) for i in (1, 3, 5)] + [170] for k, v in TIER_COLOR.items()}
TIER_RANK = {"NONE": 0, "INFO": 1, "WATCH": 2, "ELEVATED": 3, "HIGH": 4}
DEMO_DIR = ROOT / "data" / "demo"
RESULTS_DIR = ROOT / "docs" / "results"

st.set_page_config(page_title="Envital+", page_icon="🫀", layout="wide")


# ======================================================================= data sources
class SnapshotSource:
    """Pre-computed demo (synthetic, labelled)."""
    name = "Demo snapshot (synthetic data)"

    def __init__(self, path: Path):
        self.s = load_snapshot(str(path))
        self.w = self.s.windows

    def users(self) -> List[str]:
        return sorted(self.w["user_id"].unique())

    def kpis(self) -> Dict:
        a = self.s.alerts
        return {"users": len(self.users()), "windows": len(self.w),
                "actionable": int((a["kind"] == "physiological_deviation").sum()),
                "info": int((a["kind"] == "context_associated_shift").sum())}

    def heatmap(self) -> Dict:
        return tiles_geojson(self.w)

    def alerts(self, user: Optional[str] = None, min_tier: str = "WATCH", include_info: bool = True) -> pd.DataFrame:
        a = self.s.alerts.copy()
        if user:
            a = a[a["user_id"] == user]
        keep = a["tier"].map(TIER_RANK) >= TIER_RANK[min_tier]
        if include_info:
            keep |= a["tier"] == "INFO"
        a = a[keep].sort_values("start", ascending=False)
        a["headline"] = a["explanation"].map(lambda e: e["headline"])
        a["confidence_label"] = a["confidence"].map(lambda c: c["label"])
        return a

    def alert_detail(self, alert_id: str) -> Dict:
        return self.s.alerts[self.s.alerts["alert_id"] == alert_id].iloc[0].to_dict()

    def timeline(self, user: str, start, end) -> pd.DataFrame:
        w = self.w[(self.w["user_id"] == user) & (self.w["window_start"] >= start) & (self.w["window_start"] <= end)]
        return w.rename(columns={"window_start": "t", "hr_mean": "hr", "spo2_mean": "spo2", "ambient_temp_mean": "temp", "pm25_mean": "pm25"}).assign(
            hrv=lambda d: np.exp(d["lnhrv_mean"]))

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
    """Live backend."""
    name = "Live API"

    def __init__(self, base: str, token: str):
        import requests
        self.r, self.base = requests, base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}
        self.me = self._get("/auth/me")

    def _get(self, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        resp = self.r.get(f"{self.base}{path}", params=params, headers=self.headers, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def users(self):
        if not self.me.get("is_admin"):
            return [self.me["id"]]          # regular users only ever see their own data
        return [u["user_id"] for u in self._get("/users")["users"]]

    def kpis(self):
        a = self._get("/alerts", min_tier="INFO", limit=2000)["alerts"]
        return {"users": len(self.users()), "windows": None,
                "actionable": sum(x["kind"] == "physiological_deviation" for x in a),
                "info": sum(x["kind"] != "physiological_deviation" for x in a)}

    def heatmap(self):
        g = self._get("/city_heatmap")
        return g

    def alerts(self, user=None, min_tier="WATCH", include_info=True):
        a = self._get("/alerts", user_id=user, min_tier="INFO" if include_info else min_tier, limit=2000)["alerts"]
        df = pd.DataFrame(a)
        if df.empty:
            return df
        df["start"] = pd.to_datetime(df["start"], utc=True)
        df["end"] = pd.to_datetime(df["end"], utc=True)
        df["confidence_label"] = df["confidence"].map(lambda c: c["label"])
        keep = (df["tier"].map(TIER_RANK) >= TIER_RANK[min_tier]) | (df["tier"] == "INFO") if include_info else df["tier"].map(TIER_RANK) >= TIER_RANK[min_tier]
        return df[keep]

    def alert_detail(self, alert_id):
        from urllib.parse import quote
        d = self._get(f"/alerts/{quote(alert_id, safe='')}")
        d["explanation"] = d.get("explanation", {})
        d.setdefault("ctx_fraction", d.get("context_explained_fraction") or 0.0)   # API name -> snapshot name
        d["confidence"].setdefault("factors", d["confidence"].get("factors", {}))
        return d

    def span(self, user):
        try:
            w = self._get(f"/users/{user}/timeline", hours=720)["windows"]
        except self.r.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None          # signed-in user has no analysed data yet
            raise
        if not w:
            return None
        t = pd.to_datetime([x["t"] for x in w], utc=True)
        return t.min(), t.max()

    def timeline(self, user, start, end):
        hrs = max(1, int((end - start).total_seconds() // 3600) + 1)
        d = pd.DataFrame(self._get(f"/users/{user}/timeline", hours=min(720, hrs))["windows"])
        d["t"] = pd.to_datetime(d["t"], utc=True)
        d = d[(d["t"] >= start) & (d["t"] <= end)]
        d["exp_hr"] = d["expected_hr"]
        d["S"] = d["score"]
        d["alert_tier"] = d["tier_rank"].map({v: k for k, v in TIER_RANK.items()})
        return d

    def recovery(self, user):
        n = self._get(f"/users/{user}/recovery")["nights"]
        return pd.DataFrame(n)

    def association(self):
        try:
            a = self._get("/analysis/environment")
            a["table"] = pd.DataFrame(a["table"])
            return a
        except Exception:
            return None

    def evacusense(self):
        if not self.me.get("is_admin"):
            return {"integration_status": "interface_contract_only", "note": "This view is for administrators.", "people": []}
        return self._get("/evacusense/health_risk", active_within_min=int(st.session_state.get("active_win", 120)))

    def events(self, user):
        return pd.DataFrame()


def _login_form(url: str) -> None:
    import requests
    action = st.sidebar.radio("Account", ["Sign in", "Create account"], horizontal=True)
    with st.sidebar.form("auth"):
        email = st.text_input("Email")
        pw = st.text_input("Password", type="password", help="At least 10 characters")
        ok = st.form_submit_button(action)
    if not ok:
        return
    try:
        if action == "Sign in":
            r = requests.post(f"{url.rstrip('/')}/auth/login", data={"username": email, "password": pw}, timeout=30)
        else:
            r = requests.post(f"{url.rstrip('/')}/auth/register", json={"email": email, "password": pw}, timeout=30)
    except Exception as e:
        st.sidebar.error(f"Cannot reach API: {e}")
        return
    if r.ok:
        st.session_state["api_token"] = r.json()["access_token"]
        st.rerun()
    detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
    st.sidebar.error(detail if isinstance(detail, str) else "Check the email and password (10+ characters).")


@st.cache_resource(show_spinner="Loading demo data…")
def get_snapshot_source(path: str):
    return SnapshotSource(Path(path))


def get_source():
    st.sidebar.markdown("### Data source")
    default_api = os.getenv("ENVITAL_API_URL", "")
    # visitors land on the demo; the live API (with sign-in) is one click away and pre-filled from ENVITAL_API_URL
    mode = st.sidebar.radio("Source", ["Demo snapshot (synthetic)", "Live API"], index=0, label_visibility="collapsed")
    if mode.startswith("Live"):
        url = st.sidebar.text_input("API base URL", default_api or "http://localhost:8000")
        token = st.session_state.get("api_token")
        if not token:
            _login_form(url)
            st.info("Sign in (or create an account) in the sidebar to see your data from the live API.")
            st.stop()
        try:
            src = ApiSource(url, token)
        except Exception as e:
            st.session_state.pop("api_token", None)
            st.sidebar.error(f"Session expired or API unreachable: {e}")
            st.stop()
        st.sidebar.caption(f"Signed in as {src.me['email']}" + (" (admin)" if src.me.get("is_admin") else ""))
        if st.sidebar.button("Sign out"):
            st.session_state.pop("api_token", None)
            st.rerun()
        return src
    if not (DEMO_DIR / "windows.csv.gz").exists():
        st.error("Demo snapshot missing. Run `python scripts/make_demo_data.py`.")
        st.stop()
    return get_snapshot_source(str(DEMO_DIR))


# ======================================================================= charts
def timeline_figure(d: pd.DataFrame, alerts: pd.DataFrame, events: pd.DataFrame, show_truth: bool) -> go.Figure:
    fig = make_subplots(rows=5, cols=1, shared_xaxes=True, vertical_spacing=0.035,
                        row_heights=[0.24, 0.18, 0.14, 0.2, 0.24],
                        subplot_titles=("Heart rate (bpm) vs personal expectation", "HRV (ms)", "SpO₂ (%)",
                                        "Deviation score S (context-adjusted)", "Environment"))
    t = d["t"]
    fig.add_trace(go.Scatter(x=t, y=d["hr"], mode="lines", name="HR", line=dict(color="#1f3a5f", width=1.2)), 1, 1)
    if "exp_hr" in d and d["exp_hr"].notna().any():
        fig.add_trace(go.Scatter(x=t, y=d["exp_hr"], mode="lines", name="expected HR", line=dict(color="#6b7c93", dash="dot", width=1)), 1, 1)
        if "sig_hr" in d:
            fig.add_trace(go.Scatter(x=t, y=d["exp_hr"] + 3 * d["sig_hr"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip"), 1, 1)
            fig.add_trace(go.Scatter(x=t, y=d["exp_hr"] - 3 * d["sig_hr"], mode="lines", line=dict(width=0), fill="tonexty",
                                     fillcolor="rgba(107,124,147,0.15)", name="±3 robust SD", hoverinfo="skip"), 1, 1)
    fig.add_trace(go.Scatter(x=t, y=d["hrv"], mode="lines", name="HRV", line=dict(color="#2a9d8f", width=1.1)), 2, 1)
    fig.add_trace(go.Scatter(x=t, y=d["spo2"], mode="lines", name="SpO₂", line=dict(color="#6a4c93", width=1.1)), 3, 1)
    fig.add_trace(go.Scatter(x=t, y=d["S"], mode="lines", name="S", line=dict(color="#333", width=1)), 4, 1)
    fig.add_hline(y=3.5, line=dict(color="#999", dash="dash", width=1), row=4, col=1, annotation_text="flag threshold", annotation_position="top left")
    fig.add_trace(go.Scatter(x=t, y=d["temp"], mode="lines", name="Temp °C", line=dict(color="#e76f51", width=1.1)), 5, 1)
    fig.add_trace(go.Scatter(x=t, y=d["pm25"], mode="lines", name="PM2.5 µg/m³", line=dict(color="#8d6e63", width=1.1), yaxis="y10"), 5, 1)
    for a in alerts.itertuples():
        col = TIER_COLOR[a.tier]
        fig.add_vrect(x0=a.start, x1=a.end, fillcolor=col, opacity=0.22 if a.tier != "INFO" else 0.12, line_width=0, row="all", col=1)
    if show_truth and len(events):
        for e in events.itertuples():
            fig.add_vrect(x0=e.start_ts, x1=e.end_ts, line=dict(color="#222", width=1, dash="dot"), fillcolor="rgba(0,0,0,0)", row=1, col=1)
    fig.update_layout(height=900, margin=dict(l=10, r=10, t=40, b=10), legend=dict(orientation="h", y=1.04), hovermode="x unified")
    return fig


def tier_badge(tier: str) -> str:
    return f"<span style='background:{TIER_COLOR[tier]};color:#fff;padding:2px 8px;border-radius:10px;font-size:0.8rem;font-weight:600'>{tier}</span>"


def render_alert(a: Dict):
    ex = a["explanation"]
    c = a["confidence"]
    st.markdown(f"{tier_badge(a['tier'])} &nbsp; **{ex['headline']}**", unsafe_allow_html=True)
    for line in ex.get("details", []):
        st.markdown(f"- {line}")
    st.markdown(f"_{ex['context']}_")
    if ex.get("guidance"):
        st.markdown(f"**{ex['guidance']}**")
    cols = st.columns(4)
    cols[0].metric("Duration", f"{a['duration_min']} min")
    cols[1].metric("Confidence", c["label"], f"{c['score']:.2f}")
    cols[2].metric("Context-explained", f"{100 * a['ctx_fraction']:.0f}%")
    cols[3].metric("Flagged windows", a["n_flagged"])
    with st.expander("Why this confidence? (heuristic, uncalibrated)"):
        st.json(c["factors"])
    st.caption(" · ".join(ex.get("caveats", [])))


def heatmap_deck(geo: Dict) -> Optional[pdk.Deck]:
    feats = geo.get("features", [])
    if not feats:
        return None
    for f in feats:
        f["properties"]["color"] = TIER_RGBA[f["properties"]["max_tier"]]
    lons = [c[0] for f in feats for c in f["geometry"]["coordinates"][0]]
    lats = [c[1] for f in feats for c in f["geometry"]["coordinates"][0]]
    layer = pdk.Layer("GeoJsonLayer", geo, pickable=True, stroked=True, filled=True, get_fill_color="properties.color",
                      get_line_color=[40, 40, 40, 160], line_width_min_pixels=1)
    view = pdk.ViewState(latitude=float(np.mean(lats)), longitude=float(np.mean(lons)), zoom=10.5)
    tip = {"html": "<b>{max_tier}</b><br/>windows: {count} · users: {users}<br/>avg HR {avg_hr} · SpO₂ {avg_spo2}<br/>PM2.5 {avg_pm25} · {avg_temp}°C",
           "style": {"color": "white"}}
    return pdk.Deck(layers=[layer], initial_view_state=view, tooltip=tip, map_style="light")


# ======================================================================= pages
def page_overview(src):
    k = src.kpis()
    c = st.columns(4)
    c[0].metric("People", k["users"])
    c[1].metric("Actionable alerts", k["actionable"], help="Persistent, context-adjusted deviations (WATCH or higher).")
    c[2].metric("Context-associated shifts", k["info"], help="Deviations largely explained by heat / air quality (INFO).")
    c[3].metric("Windows analysed", k["windows"] if k["windows"] is not None else "–")
    st.subheader("City heatmap — highest alert tier per H3 tile")
    deck = heatmap_deck(src.heatmap())
    if deck is None:
        st.info("No located windows yet.")
    else:
        st.pydeck_chart(deck, width="stretch")
        st.caption("Tiles are H3 resolution 8. Colour = highest alert tier of any window in the tile (grey: none).")
    st.subheader("Latest alerts")
    min_tier = st.select_slider("Minimum tier", ["WATCH", "ELEVATED", "HIGH"], value="WATCH", key="ov_tier")
    a = src.alerts(None, min_tier, include_info=False)
    if a.empty:
        st.info("No alerts at this level.")
        return
    show = a[["user_id", "tier", "start", "duration_min", "confidence_label", "headline"]].head(25).copy()
    show["start"] = show["start"].dt.tz_convert("Asia/Kolkata").dt.strftime("%d %b %H:%M")
    st.dataframe(show, hide_index=True, width="stretch")


NO_DATA_HELP = ("No analysed data yet. Upload readings from a device with an API key (`POST /auth/api-keys`, then "
                "`POST /ingest_batch`) and run `POST /analyze` — see the API docs. Admins can load the synthetic cohort "
                "with `POST /demo/seed`. Or switch to **Demo snapshot** in the sidebar.")


def page_user(src):
    users = src.users()
    if not users:
        st.info(NO_DATA_HELP)
        return
    u = st.selectbox("Person", users)
    sp = src.span(u)
    if sp is None:
        st.info(NO_DATA_HELP)
        return
    lo, hi = sp
    first_scored = lo + pd.Timedelta(days=5)
    days = st.slider("Window (days)", 1, max(2, int((hi - lo).days)), min(3, max(2, int((hi - lo).days))))
    default_end = hi
    if first_scored >= hi:
        st.caption("Less than 5 days of history: the first 5 days calibrate your personal baseline, so no alerts yet.")
    default_start = min(max(first_scored, hi - pd.Timedelta(days=days)), hi - pd.Timedelta(minutes=5))
    default_start = max(lo, default_start)
    if hi <= lo:
        hi = lo + pd.Timedelta(minutes=5)
    start = st.slider("Start", min_value=lo.to_pydatetime(), max_value=hi.to_pydatetime(), value=default_start.to_pydatetime(), format="DD MMM HH:mm")
    start = pd.Timestamp(start)
    end = min(hi, start + pd.Timedelta(days=days))
    d = src.timeline(u, start, end)
    al = src.alerts(u, "WATCH", include_info=True)
    al = al[(al["end"] >= start) & (al["start"] <= end)] if len(al) else al
    ev = src.events(u)
    show_truth = False
    if len(ev):
        show_truth = st.checkbox("Overlay simulated ground-truth events (dotted boxes, demo data only)", value=True)
        ev = ev[(ev["end_ts"] >= start) & (ev["start_ts"] <= end)]
    st.plotly_chart(timeline_figure(d, al, ev, show_truth), width="stretch")
    st.caption("Shaded bands: alerts coloured by tier (blue INFO · yellow WATCH · orange ELEVATED · red HIGH). The first 5 days are calibration only.")
    if al.empty:
        st.success("No alerts in this period.")
        return
    for row in al.sort_values("start").itertuples():
        with st.expander(f"{row.tier} · {pd.Timestamp(row.start).tz_convert('Asia/Kolkata').strftime('%d %b %H:%M')} · {row.duration_min} min"):
            render_alert(src.alert_detail(row.alert_id))


def page_recovery(src):
    users = src.users()
    if not users:
        st.info(NO_DATA_HELP)
        return
    u = st.selectbox("Person", users, key="rec_user")
    r = src.recovery(u)
    ok = r[r["status"] == "ok"].copy() if "status" in r else r
    if ok.empty:
        st.info("Not enough nights yet (needs 3 nights of history).")
        return
    ok["night"] = ok["night_of"].astype(str)
    fig = go.Figure(go.Bar(x=ok["night"], y=ok["score"], marker_color=["#d1495b" if s < 35 else "#2a9d8f" if s > 65 else "#9aa5b1" for s in ok["score"]]))
    fig.add_hline(y=50, line=dict(dash="dot", color="#666"), annotation_text="your typical")
    fig.update_layout(height=320, yaxis=dict(range=[0, 100], title="Recovery score"), margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, width="stretch")
    st.caption("50 = typical for this person. Built from sleep HRV (40%), sleeping HR (30%), sleep duration (20%) and sleeping SpO₂ (10%), each compared with the person's own last nights.")
    last = ok.sort_values("night").iloc[-1]
    st.markdown(f"**Latest night ({last['night']}): {last['score']:.0f} — {last['label']}**")
    comps = last["components"] if isinstance(last["components"], dict) else {}
    rows = [{"component": k, "value": v["value"], "your usual": v["usual"], "z (favourable +)": v["z_favourable"], "weight": v["weight"]}
            for k, v in comps.items() if v]
    st.dataframe(pd.DataFrame(rows), hide_index=True)
    for dline in (last.get("drivers") or []):
        st.markdown(f"- {dline}")
    if isinstance(last.get("env_note"), str):
        st.caption(last["env_note"])


def page_env(src):
    st.markdown("Associations between **deviation from each person's own baseline** and **exposure relative to their usual exposure at that time of day** "
                "(sleep/rest windows only). Intervals are block-bootstrapped over person-days.")
    a = src.association()
    if not a:
        st.info("No association results available yet.")
        return
    t = a["table"]
    lag = st.radio("Lag between exposure and physiology", sorted(t["lag_min"].unique()), horizontal=True, format_func=lambda x: f"{x} min")
    tt = t[t["lag_min"] == lag].copy()
    fig = go.Figure()
    for env, g in tt.groupby("environment"):
        fig.add_trace(go.Scatter(x=g["spearman_rho"], y=g["metric"], mode="markers", name=env,
                                 error_x=dict(type="data", symmetric=False, array=g["rho_ci_hi"] - g["spearman_rho"], arrayminus=g["spearman_rho"] - g["rho_ci_lo"]),
                                 marker=dict(size=10)))
    fig.add_vline(x=0, line=dict(color="#666", dash="dot"))
    fig.update_layout(height=330, xaxis_title="Spearman ρ (positive = more adverse readings with higher exposure)", margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, width="stretch")
    st.dataframe(tt[["environment", "metric", "n_windows", "spearman_rho", "rho_ci_lo", "rho_ci_hi", "q4_minus_q1_sd", "reliable", "reading"]], hide_index=True)
    st.warning(a["caveat"])
    for n in a["notes"]:
        st.caption("• " + n)


def page_interop(src):
    st.markdown("**EvacuSense health-risk payload** — an *interface contract* showing what Envital+ could publish so an evacuation system "
                "could order attention. **This is not an integration**; `priority_hint` is an ordering aid, not a triage decision.")
    st.number_input("Treat alerts that ended within the last N minutes as active", 10, 1440, 120, 10, key="active_win")
    p = src.evacusense()
    st.metric("People with an active alert", len(p["people"]))
    st.json(p)


def page_eval():
    f = RESULTS_DIR / "ablation.csv"
    if not f.exists():
        st.info("Run `python scripts/run_evaluation.py` to generate evaluation results.")
        return
    st.markdown("Held-out **synthetic** test seeds (never used for tuning). These numbers describe behaviour under the simulator's assumptions — not clinical performance.")
    t = pd.read_csv(f)
    st.dataframe(t[["variant", "event_recall", "median_latency_min", "false_alerts/user/day", "window_precision", "window_recall", "window_f1"]].round(3), hide_index=True, width="stretch")
    fig = go.Figure(go.Bar(x=t["variant"].str.slice(0, 2), y=t["false_alerts/user/day"], marker_color="#d1495b", name="False alerts / user-day"))
    fig.update_layout(height=280, title="False alerts per user-day by variant", margin=dict(l=10, r=10, t=40, b=10))
    st.plotly_chart(fig, width="stretch")
    md = RESULTS_DIR / "SUMMARY.md"
    if md.exists():
        st.markdown(md.read_text())


def page_about():
    st.markdown(f"""
**Envital+** combines wearable physiology (HR, HRV, SpO₂, sleep, activity) with environmental context (temperature, humidity, PM2.5, AQI) to surface *unusual, persistent patterns relative to a person's own baseline*.

**Pipeline** — clean → 5-min windows → personal baselines (robust, per activity-state × time-of-day) → context adjustment (heat / air quality, learned per person with priors) → deviation score *S* → Isolation-Forest check for joint deviations → **N-of-M persistence** → severity tiers → plain-language explanation with confidence.

**Guardrails** — never diagnoses · isolated readings never alert · alerts carry confidence and context · INFO tier for shifts explained by environment · absolute low-SpO₂ safety floor · interface to EvacuSense is a *contract only*.

**Limitations** — demo data is synthetic; evaluation reflects the simulator's assumptions; wearable SpO₂ is noisy; context effects are associations; confidence is a heuristic, not a calibrated probability.

> {DISCLAIMER}
""")


# ======================================================================= main
def _safe(page, src):
    """One failing API call shouldn't take down the whole dashboard: show a readable message in that tab instead."""
    import requests
    try:
        page(src)
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else None
        if code == 401:
            st.session_state.pop("api_token", None)
            st.warning("Your session expired. Sign in again in the sidebar.")
        elif code == 429:
            st.warning("Too many requests. Wait a minute and refresh.")
        else:
            st.error(f"The API returned an error ({code}). Try again shortly.")
    except requests.RequestException:
        st.error("Can't reach the API right now (the free server may be waking up, ~50 s). Refresh in a minute.")


def main():
    st.title("🫀 Envital+")
    st.caption("Context-aware wearable anomaly detection · research prototype")
    src = get_source()
    st.sidebar.info(DISCLAIMER)
    tabs = st.tabs(["Overview", "Person", "Recovery", "Environment", "EvacuSense interface", "Evaluation", "About"])
    with tabs[0]:
        _safe(page_overview, src)
    with tabs[1]:
        _safe(page_user, src)
    with tabs[2]:
        _safe(page_recovery, src)
    with tabs[3]:
        _safe(page_env, src)
    with tabs[4]:
        _safe(page_interop, src)
    with tabs[5]:
        page_eval()
    with tabs[6]:
        page_about()


main()
