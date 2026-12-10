"""Person: a plain-language verdict, what was off and where, what to do, then each graph with its own explanation."""
from __future__ import annotations

import math
from typing import Dict, List

import pandas as pd
import plotly.graph_objects as go
import pydeck as pdk
import streamlit as st

from dashboard import insights as ins
from dashboard import theme as T

NO_DATA_HELP = ("No analysed data yet. Upload readings from a device with an API key (`POST /auth/api-keys`, then "
                "`POST /ingest_batch`) and run `POST /analyze` — see the API docs. Admins can load the synthetic cohort "
                "with `POST /demo/seed`. Or switch to **Demo snapshot** in the sidebar.")
MAX_DETAILED = 8


def pick_period(src, key: str):
    """Person + period controls shared by the Person tab. Returns (user, start, end) or None."""
    users = src.users()
    if not users:
        st.info(NO_DATA_HELP)
        return None
    c = st.columns([2, 2, 3])
    u = c[0].selectbox("Person", users, key=f"{key}_user") if len(users) > 1 else users[0]
    sp = src.span(u)
    if sp is None:
        st.info(NO_DATA_HELP)
        return None
    lo, hi = sp
    total_days = max(1, int((hi - lo).total_seconds() // 86400) + 1)
    days = c[1].select_slider("How many days to show", options=[d for d in (1, 2, 3, 5, 7, 10, 14, 21, 30) if d <= max(1, total_days)] or [1],
                              value=min(3, total_days) if min(3, total_days) in (1, 2, 3) else 1, key=f"{key}_days")
    ends = pd.date_range(lo.normalize() + pd.Timedelta(days=1), hi.normalize() + pd.Timedelta(days=1), freq="D")
    end_opts = [min(hi, t) for t in ends] or [hi]
    end = c[2].select_slider("Ending on", options=end_opts, value=end_opts[-1],
                             format_func=lambda t: pd.Timestamp(t).tz_convert(ins.TZ).strftime("%d %b"), key=f"{key}_end")
    end = pd.Timestamp(end)
    start = max(lo, end - pd.Timedelta(days=days))
    if lo + pd.Timedelta(days=5) >= end:
        st.caption("The first 5 days of data calibrate the personal baseline, so alerts only start after that.")
    return u, start, end


# ------------------------------------------------------------------ alert cards
def _details(src, al: pd.DataFrame) -> List[Dict]:
    out = []
    order = al.assign(_r=al["tier"].map(T.TIER_RANK)).sort_values(["_r", "start"], ascending=[False, False])
    for row in order.head(MAX_DETAILED).itertuples():
        d = src.alert_detail(row.alert_id)
        d["_tier"] = row.tier
        out.append(d)
    return sorted(out, key=lambda d: pd.Timestamp(d["start"]))


def _alert_card(n: int, d: Dict) -> None:
    tier = d["_tier"]
    col = T.TIERS[tier]["color"]
    off = ins.whats_off(d)
    reasons = ins.likely_reasons(d)
    acts = ins.actions_for(tier, bool(d.get("guardrail")), [o["metric"] for o in off], d.get("env"))
    conf = d.get("confidence") or {}
    where = ins.place_name(d.get("lat"), d.get("lon"))
    off_html = "".join(f"<li>{T.e(o['text'])}</li>" for o in off) or "<li>Your readings were a little different from your usual.</li>"
    why_html = "".join(f"<li>{T.e(r)}</li>" for r in reasons) or "<li>No clear outside cause.</li>"
    act_html = "".join(f"<li>{T.e(a['icon'])} <b>{T.e(a['title'])}.</b> {T.e(a['text'])}</li>" for a in acts[:3])
    conf_s = float(conf.get("score") or 0)
    body = (f"<div style='display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:8px'>{T.pill(tier)}"
            f"<span class='ev-muted'>🕒 {T.e(ins.when(d['start']))} · lasted {T.e(ins.duration_words(d.get('duration_min')))} · 📍 {T.e(where)}</span></div>"
            f"<p><b>{T.e(ins.friendly_headline(d))}</b></p>"
            f"<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px'>"
            f"<div><b>What changed</b><ul>{off_html}</ul></div>"
            f"<div><b>Likely reason</b><ul>{why_html}</ul></div>"
            f"<div><b>What you can do</b><ul>{act_html}</ul></div></div>"
            f"<div class='ev-muted' style='margin-top:4px'>How sure we are: {T.e(conf.get('label', '–'))} ({conf_s:.0%})</div>"
            f"{T.bar(conf_s, col)}")
    T.html(f"<div class='ev-card' style='border-left:4px solid {col}'><h4><span class='ev-step' style='background:{col}'>{n}</span>"
           f"Alert {n}</h4>{body}</div>")


# ------------------------------------------------------------------ map of where things happened
def _where_map(d: pd.DataFrame, details: List[Dict]) -> pdk.Deck | None:
    pts = d.dropna(subset=["lat", "lon"]) if {"lat", "lon"} <= set(d.columns) else pd.DataFrame()
    if pts.empty and not details:
        return None
    layers = []
    if len(pts):
        step = max(1, len(pts) // 600)
        p = pts.iloc[::step]
        path = [[float(x), float(y)] for x, y in zip(p["lon"], p["lat"])]
        layers.append(pdk.Layer("PathLayer", [{"path": path}], id="path", get_path="path", get_color=T.hex_rgb(T.BLUE) + [120],
                                width_min_pixels=2, rounded=True))
        cloud = p.assign(col=p["tier_rank"].map(lambda r: T.hex_rgb([T.GOOD, T.BLUE, T.WARN, T.SERIOUS, T.CRITICAL][int(r)]) + [180]))
        layers.append(pdk.Layer("ScatterplotLayer", cloud[["lat", "lon", "col"]].to_dict("records"), id="readings",
                                get_position=["lon", "lat"], get_fill_color="col", get_radius=25, radius_min_pixels=2))
    marks = []
    for i, a in enumerate(details, 1):
        if a.get("lat") is None or a.get("lon") is None:
            continue
        c = T.hex_rgb(T.TIERS[a["_tier"]]["color"])
        off = ins.whats_off(a)
        what = off[0]["short"] if off else T.TIERS[a["_tier"]]["label"].lower()
        label = f"{i} · {ins.when(a['start'])}\n{what}" + (f", {ins._main_state(a)}" if ins._main_state(a) else "")
        marks.append({"lat": float(a["lat"]), "lon": float(a["lon"]), "n": str(i), "col": c + [235], "halo": c + [45],
                      "ring": c + [200], "label": label,
                      "tip": f"Alert {i} ({T.TIERS[a['_tier']]['label']}), {ins.place_name(a['lat'], a['lon'])}: "
                             f"{ins.friendly_headline(a)}"})
    if marks:
        layers.append(pdk.Layer("ScatterplotLayer", marks, id="halo", get_position=["lon", "lat"], get_fill_color="halo",
                                get_radius=450, radius_min_pixels=22, stroked=True, get_line_color="ring",
                                line_width_min_pixels=1.5))
        layers.append(pdk.Layer("ScatterplotLayer", marks, id="marks", get_position=["lon", "lat"], get_fill_color="col",
                                get_radius=90, radius_min_pixels=10, stroked=True, get_line_color=[255, 255, 255, 255],
                                line_width_min_pixels=2, pickable=True))
        layers.append(pdk.Layer("TextLayer", marks, id="labels", get_position=["lon", "lat"], get_text="n", get_size=13,
                                get_color=[13, 27, 42, 255], font_weight=800, get_alignment_baseline="'center'"))
        # callout next to each marker: when it happened and what changed
        layers.append(pdk.Layer("TextLayer", marks, id="callouts", get_position=["lon", "lat"], get_text="label", get_size=12,
                                get_color=[230, 237, 246, 255], get_text_anchor="'start'", get_alignment_baseline="'center'",
                                get_pixel_offset=[30, 0], background=True, get_background_color=[27, 38, 59, 230],
                                get_border_color="ring", get_border_width=1, background_padding=[8, 5, 8, 5],
                                line_height=1.3, character_set="'auto'", font_family="'Helvetica Neue, Arial, sans-serif'"))
    src = pts if len(pts) else pd.DataFrame(marks)
    span = max(float(src["lat"].max() - src["lat"].min()), float(src["lon"].max() - src["lon"].min()), 0.004)
    zoom = max(9.5, min(15.0, math.log2(360 / span) - 2.0))
    # shift the view east so the labels to the right of the markers stay on screen
    lon_c = float((src["lon"].max() + src["lon"].min()) / 2) + (0.35 * 360 / 2 ** zoom if marks else 0.0)
    view = pdk.ViewState(latitude=float((src["lat"].max() + src["lat"].min()) / 2), longitude=lon_c, zoom=zoom, pitch=0)
    return pdk.Deck(layers=layers, initial_view_state=view, map_style="dark", map_provider="carto",
                    tooltip={"text": "{tip}", "style": {"backgroundColor": T.SURFACE_2, "color": T.TEXT}})


# ------------------------------------------------------------------ charts
def _shade(fig: go.Figure, details: List[Dict], d: pd.DataFrame | None = None, col: str | None = None,
           metric: str | None = None) -> None:
    """Shade each alert and, where this chart's signal was part of it, point at it with a short explanation."""
    k = 0
    for i, a in enumerate(details, 1):
        c = T.TIERS[a["_tier"]]["color"]
        fig.add_vrect(x0=a["start"], x1=a["end"], fillcolor=c, opacity=0.18, line_width=0)
        fig.add_annotation(x=a["start"], y=0.98, yref="paper", text=str(i), showarrow=False, yanchor="top", xanchor="left",
                           font=dict(color=T.BG, size=11), bgcolor=c, borderpad=3)
        note = ins.chart_note(i, a, metric) if metric else ""
        if not note or d is None or col not in d:
            continue
        seg = d[(d["t"] >= a["start"]) & (d["t"] <= a["end"])][col].dropna()
        if seg.empty:
            continue
        mid = pd.Timestamp(a["start"]) + (pd.Timestamp(a["end"]) - pd.Timestamp(a["start"])) / 2
        up = metric != "spo2"
        fig.add_annotation(x=mid, y=float(seg.median()), text=note, showarrow=True, arrowhead=2, arrowsize=1, arrowwidth=1.5,
                           arrowcolor=c, ax=60 if k % 2 == 0 else -60, ay=-55 if up else 45, align="left",
                           bgcolor=T.SURFACE_2, bordercolor=c, borderwidth=1, borderpad=5, font=dict(size=11, color=T.TEXT))
        k += 1


def _truth(fig: go.Figure, ev: pd.DataFrame) -> None:
    for e in ev.itertuples():
        fig.add_vrect(x0=e.start_ts, x1=e.end_ts, line=dict(color=T.MUTED, width=1, dash="dot"), fillcolor="rgba(0,0,0,0)")


def _base(title: str, ytitle: str, height=280) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(title=dict(text=title, font=dict(size=15)), height=height, yaxis_title=ytitle,
                      margin=dict(l=10, r=10, t=78, b=10))
    return fig


def _charts(d: pd.DataFrame, details: List[Dict], ev: pd.DataFrame) -> None:
    t = d["t"]
    T.section("Your readings, explained", "📈")
    st.caption("Numbered shaded bands match the numbered alerts above. Hover any line for exact values.")

    # heart rate
    fig = _base("Heart rate compared with your normal range", "beats per minute")
    if {"exp_hr", "sig_hr"} <= set(d.columns) and d["sig_hr"].notna().any():
        fig.add_trace(go.Scatter(x=t, y=d["exp_hr"] + 3 * d["sig_hr"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=t, y=d["exp_hr"] - 3 * d["sig_hr"], mode="lines", line=dict(width=0), fill="tonexty",
                                 fillcolor=T.rgba(T.AQUA, .16), name="Your normal range", hoverinfo="skip"))
    if "exp_hr" in d and d["exp_hr"].notna().any():
        fig.add_trace(go.Scatter(x=t, y=d["exp_hr"], mode="lines", name="Expected for you", line=dict(color=T.AQUA, width=1.5, dash="dot")))
    fig.add_trace(go.Scatter(x=t, y=d["hr"], mode="lines", name="Your heart rate", line=dict(color=T.MAGENTA, width=1.6)))
    _shade(fig, details, d, "hr", "hr")
    _truth(fig, ev)
    T.plot(fig, key="p_hr")
    T.how_to_read("The pink line is your heart rate. The green band is what is normal for you at that time of day and activity "
                  "(it moves up when you exercise and down when you sleep). Pink outside the band for a long time is what raises alerts.")
    T.story(ins.hr_story(d))

    c1, c2 = st.columns(2)
    with c1:
        fig = _base("Heart rate variability (HRV)", "milliseconds")
        if "exp_hrv" in d and d["exp_hrv"].notna().any():
            fig.add_trace(go.Scatter(x=t, y=d["exp_hrv"], mode="lines", name="Your usual", line=dict(color=T.MUTED, width=1.5, dash="dot")))
        fig.add_trace(go.Scatter(x=t, y=d["hrv"], mode="lines", name="HRV", line=dict(color=T.AQUA, width=1.4)))
        _shade(fig, details, d, "hrv", "lnhrv")
        T.plot(fig, key="p_hrv")
        T.how_to_read("HRV is the tiny variation between heartbeats. Higher usually means relaxed and recovered; "
                      "a drop below your dotted usual line can mean stress, poor sleep or illness.")
        T.story(ins.hrv_story(d))
    with c2:
        fig = _base("Blood oxygen (SpO₂)", "percent")
        fig.add_hrect(y0=80, y1=ins.SPO2_LOW, fillcolor=T.CRITICAL, opacity=0.08, line_width=0)
        fig.add_hline(y=95, line=dict(color=T.GOOD, dash="dot", width=1.2), annotation_text="healthy ≥ 95%", annotation_position="bottom right")
        fig.add_hline(y=ins.SPO2_LOW, line=dict(color=T.CRITICAL, dash="dash", width=1.2), annotation_text="check if it stays below 94%",
                      annotation_position="bottom left")
        fig.add_trace(go.Scatter(x=t, y=d["spo2"], mode="lines", name="SpO₂", line=dict(color=T.BLUE, width=1.4)))
        _shade(fig, details, d, "spo2", "spo2")
        lo = d["spo2"].min() if d["spo2"].notna().any() else 90
        fig.update_yaxes(range=[min(88, (lo or 90) - 1), 100.5])
        T.plot(fig, key="p_spo2")
        T.how_to_read("How much oxygen your blood carries. Most healthy people read 95–100%. The red zone below 94% is worth "
                      "checking if it lasts; short dips are often the sensor.")
        T.story(ins.spo2_story(d))

    # deviation score with traffic-light zones
    fig = _base("Overall “how unusual” score", "score")
    top = max(6.0, float(d["S"].max() or 0) + 0.5) if "S" in d and d["S"].notna().any() else 6
    for y0, y1, c in ((0, 2, T.GOOD), (2, ins.FLAG_SCORE, T.WARN), (ins.FLAG_SCORE, top, T.CRITICAL)):
        fig.add_hrect(y0=y0, y1=y1, fillcolor=c, opacity=0.07, line_width=0)
    fig.add_hline(y=ins.FLAG_SCORE, line=dict(color=T.CRITICAL, dash="dash", width=1.2), annotation_text="unusual",
                  annotation_position="top left")
    fig.add_trace(go.Scatter(x=t, y=d["S"], mode="lines", name="Score", line=dict(color=T.TEXT, width=1.2)))
    _shade(fig, details, d, "S", "score")
    fig.update_yaxes(range=[0, top])
    T.plot(fig, key="p_score")
    T.how_to_read("One number that combines how far heart rate, HRV and blood oxygen are from your normal, after removing the part "
                  "explained by heat and air. Green = normal for you, yellow = a bit off, red = unusual. A single spike is ignored; "
                  "an alert needs the score to stay high.")
    T.story(ins.score_story(d))

    c1, c2 = st.columns(2)
    with c1:
        fig = _base("Temperature around you", "°C", 240)
        fig.add_trace(go.Scatter(x=t, y=d["temp"], mode="lines", name="Temperature", line=dict(color=T.ORANGE, width=1.4),
                                 fill="tozeroy", fillcolor=T.rgba(T.ORANGE, .08)))
        fig.add_hline(y=ins.HOT, line=dict(color=T.WARN, dash="dot", width=1), annotation_text="hot (35°C)")
        fig.update_yaxes(rangemode="normal")
        T.plot(fig, key="p_temp")
    with c2:
        fig = _base("Air pollution around you (PM2.5)", "µg/m³", 240)
        fig.add_trace(go.Scatter(x=t, y=d["pm25"], mode="lines", name="PM2.5", line=dict(color=T.VIOLET, width=1.4),
                                 fill="tozeroy", fillcolor=T.rgba(T.VIOLET, .10)))
        fig.add_hline(y=ins.PM25_POOR, line=dict(color=T.WARN, dash="dot", width=1), annotation_text="poor (55)")
        fig.add_hline(y=ins.PM25_VERY_POOR, line=dict(color=T.CRITICAL, dash="dot", width=1), annotation_text="very poor (90)")
        T.plot(fig, key="p_pm")
    T.how_to_read("Your surroundings change your body. Envital+ learns how heat and pollution usually move your readings and "
                  "subtracts that before deciding whether something is unusual.")
    T.story(ins.env_story(d))


# ------------------------------------------------------------------ page
def render(src) -> None:
    sel = pick_period(src, "p")
    if sel is None:
        return
    u, start, end = sel
    d = src.timeline(u, start, end)
    if d is None or d.empty:
        st.info("No readings in this period. Pick a different end date.")
        return
    for col in ("hr", "hrv", "spo2", "S", "temp", "pm25", "exp_hr", "sig_hr", "exp_hrv", "lat", "lon"):
        if col in d or col in ("hr", "hrv", "spo2", "S", "temp", "pm25"):
            d[col] = pd.to_numeric(d[col], errors="coerce") if col in d else float("nan")
    al = src.alerts(u, "WATCH", include_info=True)
    al = al[(al["end"] >= start) & (al["start"] <= end)] if len(al) else al
    details = _details(src, al) if len(al) else []
    actionable = [x for x in details if x["_tier"] != "INFO"]

    status = ins.person_status(al)
    T.status_banner(status["tier"], status["title"], status["text"])

    hr, hrv, sp = d["hr"].dropna(), d["hrv"].dropna(), d["spo2"].dropna()
    daily = d.set_index("t").resample("6h").mean(numeric_only=True)
    k = st.columns(4)
    k[0].metric("Average heart rate", f"{hr.mean():.0f} bpm" if len(hr) else "–", border=True,
                chart_data=daily["hr"].dropna().round(1).tolist(), chart_type="area", help="Each point is a 6-hour average.")
    k[1].metric("Average HRV", f"{hrv.mean():.0f} ms" if len(hrv) else "–", border=True,
                chart_data=daily["hrv"].dropna().round(1).tolist(), chart_type="area", help="Higher is usually better.")
    k[2].metric("Lowest blood oxygen", f"{sp.min():.1f} %" if len(sp) else "–", border=True,
                chart_data=daily["spo2"].dropna().round(2).tolist(), chart_type="line", help="Healthy is usually 95–100%.")
    k[3].metric("Unusual stretches", len(actionable), delta=f"{len(details) - len(actionable)} explained by surroundings",
                delta_color="off", delta_arrow="off", border=True)

    worst = max(actionable, key=lambda x: T.TIER_RANK[x["_tier"]]) if actionable else None
    metrics = sorted({o["metric"] for x in actionable for o in ins.whats_off(x)})
    acts = ins.actions_for(worst["_tier"] if worst else status["tier"], any(x.get("guardrail") for x in actionable),
                           metrics, (worst or (details[0] if details else {})).get("env"))

    left, right = st.columns([3, 2])
    with left:
        T.section("Where it happened", "📍")
        deck = _where_map(d, details)
        if deck is not None:
            st.pydeck_chart(deck, height=380, key="p_map")
            T.html("<div class='ev-legend'>" + "".join(T.pill(t) for t in ("NONE", "INFO", "WATCH", "ELEVATED", "HIGH")) + "</div>")
            T.how_to_read("The blue line is where you went. Small dots are your readings, coloured by how unusual they were. "
                          "Each numbered circle marks the area where an unusual stretch started, with a label saying when and what "
                          "changed. The numbers match the cards and the graphs below. Hover a circle for more.")
    with right:
        T.section("What you can do", "🧭")
        T.actions(acts)
        st.caption("Suggestions, not medical advice. Envital+ does not diagnose.")

    if details:
        T.section("What was off", "🔍")
        st.caption("Each card is one stretch of time when your readings stayed away from your own normal. "
                   + (f"Showing the {MAX_DETAILED} most important." if len(al) > MAX_DETAILED else ""))
        for i, x in enumerate(details, 1):
            _alert_card(i, x)
    ev = src.events(u)
    if len(ev):
        ev = ev[(ev["end_ts"] >= start) & (ev["start_ts"] <= end)]
        if not st.toggle("Show the simulated 'true' events (dotted outlines, demo data only)", value=False, key="p_truth"):
            ev = ev.iloc[0:0]
    _charts(d, details, ev)
