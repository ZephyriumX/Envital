"""City map: H3 tiles coloured by a chosen measure, click a tile to zoom in and see that area's analysis."""
from __future__ import annotations

import math
from typing import Dict, List, Optional

import pandas as pd
import plotly.graph_objects as go
import h3
import pydeck as pdk
import streamlit as st

from dashboard import insights as ins
from dashboard import theme as T

# measure -> (property, ramp, legend low text, legend high text, domain function, tooltip formatter, explanation)
MEASURES: Dict[str, Dict] = {
    "Unusual readings": {
        "prop": "flagged_share", "ramp": T.RAMPS["red"], "fmt": lambda v: f"{v:.1%}",
        "domain": lambda vals: (0.0, max(0.05, _q(vals, 0.95))),
        "explain": "Share of 5-minute readings in this area that were part of an alert (WATCH or higher): a lasting change from "
                   "that person's own normal that heat or air did not explain. Dim tiles are calm; bright tiles are hotspots."},
    "Air pollution (PM2.5)": {
        "prop": "avg_pm25", "ramp": T.RAMPS["violet"], "fmt": lambda v: f"{v:.0f} µg/m³",
        "domain": lambda vals: (0.0, 200.0),
        "explain": "Average fine-particle pollution where readings were taken. Above 55 µg/m³ is poor, above 90 very poor."},
    "Temperature": {
        "prop": "avg_temp", "ramp": T.RAMPS["orange"], "fmt": lambda v: f"{v:.1f} °C",
        "domain": lambda vals: (min(vals, default=20), max(vals, default=40)),
        "explain": "Average outdoor temperature. Heat raises heart rate on its own, which Envital+ adjusts for."},
    "Average heart rate": {
        "prop": "avg_hr", "ramp": T.RAMPS["magenta"], "fmt": lambda v: f"{v:.0f} bpm",
        "domain": lambda vals: (min(vals, default=55), max(vals, default=95)),
        "explain": "Average heart rate of readings in the area (all activities mixed, so busy areas read higher)."},
    "Amount of data": {
        "prop": "count", "ramp": T.RAMPS["blue"], "fmt": lambda v: f"{v:,.0f} readings",
        "domain": lambda vals: (0.0, math.log10(max(vals, default=10))), "log": True,
        "explain": "How many 5-minute readings were taken in the area. More data means a more reliable estimate."},
}


def _q(vals, q):
    s = pd.Series([v for v in vals if v is not None], dtype=float)
    return float(s.quantile(q)) if len(s) else 0.0


def tile_rows(geo: Dict) -> List[Dict]:
    rows = []
    for f in geo.get("features", []):
        p = dict(f["properties"])
        ring = f["geometry"]["coordinates"][0]
        lat = p.get("lat") or sum(c[1] for c in ring) / len(ring)
        lon = p.get("lon") or sum(c[0] for c in ring) / len(ring)
        p.update(polygon=ring, lat=lat, lon=lon, place=ins.place_name(lat, lon))
        if p.get("flagged_share") is None:
            p["flagged_share"] = 0.0
        rows.append(p)
    return rows


def _colour(rows: List[Dict], measure: str) -> None:
    m = MEASURES[measure]
    vals = [r[m["prop"]] for r in rows if r.get(m["prop"]) is not None]
    if m.get("log"):
        vals = [math.log10(max(1, v)) for v in vals]
    lo, hi = m["domain"](vals)
    span = (hi - lo) or 1.0
    for r in rows:
        v = r.get(m["prop"])
        if v is None:
            r["color"] = [90, 100, 120, 70]
            r["value_txt"] = "no data"
            continue
        x = math.log10(max(1, v)) if m.get("log") else v
        r["color"] = T.ramp_color(m["ramp"], (x - lo) / span, 215)
        r["value_txt"] = m["fmt"](v)
        r["unusual_txt"] = f"{(r.get('flagged_share') or 0):.1%}"
        r["pm_txt"] = "–" if r.get("avg_pm25") is None else f"{r['avg_pm25']:.0f}"
        r["temp_txt"] = "–" if r.get("avg_temp") is None else f"{r['avg_temp']:.1f}"
        r["hr_txt"] = "–" if r.get("avg_hr") is None else f"{r['avg_hr']:.0f}"
    m["_lo"], m["_span"] = lo, span
    m["lo_txt"] = m["fmt"](10 ** lo if m.get("log") else lo)
    m["hi_txt"] = m["fmt"](10 ** hi if m.get("log") else hi)


TOOLTIP = {"html": "<div style='font-family:Inter,sans-serif'><b style='font-size:14px'>{place}</b><br/>"
                   "<span style='color:#a3b1c6'>Selected measure:</span> <b>{value_txt}</b><br/>"
                   "Unusual readings: {unusual_txt} · PM2.5 {pm_txt} µg/m³<br/>Temp {temp_txt} °C · Avg HR {hr_txt} bpm<br/>"
                   "<span style='color:#a3b1c6'>{kind} · {count} readings · {users} people · click to analyse</span></div>",
           "style": {"backgroundColor": T.SURFACE_2, "color": T.TEXT, "border": f"1px solid {T.BORDER}", "borderRadius": "10px"}}


RING_WEIGHT = (1.0, 0.45, 0.15)     # how much a tile's readings count for itself, its neighbours, and the next ring


def smooth_surface(rows: List[Dict], measure: str) -> List[Dict]:
    """Spread each area's value over the hexagons around it (distance-weighted), so the map shows a continuous
    surface of estimated conditions instead of isolated boxes. Opacity follows how much data is behind each estimate."""
    m = MEASURES[measure]
    acc: Dict[str, List[float]] = {}
    src: Dict[str, Dict] = {}
    for r in rows:
        v = r.get(m["prop"])
        if v is None:
            continue
        for d, ring in enumerate(h3.grid_ring(r["h3_index"], k) for k in range(len(RING_WEIGHT))):
            for h in ring:
                w = RING_WEIGHT[d] * math.sqrt(r["count"])
                a = acc.setdefault(h, [0.0, 0.0, 0.0])
                a[0] += w * v
                a[1] += w
                if w > a[2]:
                    a[2] = w
                    src[h] = r
    if not acc:
        return []
    wmax = max(a[1] for a in acc.values())
    out = []
    for h, (sv, sw, _) in acc.items():
        v = sv / sw
        x = math.log10(max(1, v)) if m.get("log") else v
        conf = min(1.0, math.sqrt(sw / wmax) * 1.6)
        col = T.ramp_color(m["ramp"], (x - m["_lo"]) / m["_span"], int(35 + 140 * conf))
        near = src[h]
        ring = [[lng, lat] for lat, lng in h3.cell_to_boundary(h)]
        out.append({"h3_index": near["h3_index"], "cell": h, "polygon": ring, "color": col,
                    "place": ins.place_name(*h3.cell_to_latlng(h)), "value_txt": m["fmt"](v),
                    "unusual_txt": near.get("unusual_txt", "–"), "pm_txt": near.get("pm_txt", "–"),
                    "temp_txt": near.get("temp_txt", "–"), "hr_txt": near.get("hr_txt", "–"),
                    "count": near["count"], "users": near["users"],
                    "kind": "measured here" if h in {r["h3_index"] for r in rows} else "estimated from nearby readings"})
    return out


def home_tile(src, user: str) -> Optional[str]:
    """Where a person usually sleeps (their most common tile at night), used for the 'you live here' marker."""
    key = f"_home_{user}"
    if key not in st.session_state:
        tile = None
        try:
            sp = src.span(user)
            if sp is not None:
                d = src.timeline(user, sp[0], sp[1])
                d = d.dropna(subset=["lat", "lon"]) if {"lat", "lon"} <= set(d.columns) else d.iloc[0:0]
                night = d[d["state"] == "sleep"] if "state" in d and (d["state"] == "sleep").any() else d
                if len(night):
                    tiles = [h3.latlng_to_cell(float(a), float(b), 8) for a, b in zip(night["lat"], night["lon"])]
                    tile = pd.Series(tiles).mode().iloc[0]
        except Exception:
            tile = None
        st.session_state[key] = tile
    return st.session_state[key]


def city_deck(rows: List[Dict], selected: Optional[str], measure: str, alerts: Optional[pd.DataFrame],
              labels: List[Dict], home: Optional[Dict]) -> pdk.Deck:
    surface = smooth_surface(rows, measure)
    sel = [r for r in rows if r["h3_index"] == selected]
    layers = [pdk.Layer("PolygonLayer", surface, id="tiles", get_polygon="polygon", get_fill_color="color",
                        stroked=False, pickable=True, auto_highlight=True, highlight_color=[255, 255, 255, 70]),
              # thin outline on the areas where readings were actually taken
              pdk.Layer("PolygonLayer", rows, id="measured", get_polygon="polygon", filled=False, stroked=True,
                        get_line_color=[255, 255, 255, 110], line_width_min_pixels=1, pickable=False)]
    if alerts is not None and len(alerts):
        pts = alerts.dropna(subset=["lat", "lon"]).assign(
            col=lambda a: a["tier"].map(lambda t: T.hex_rgb(T.TIERS[t]["color"]) + [230]))
        layers.append(pdk.Layer("ScatterplotLayer", pts[["lat", "lon", "col"]].to_dict("records"), id="alerts",
                                get_position=["lon", "lat"], get_fill_color="col", get_radius=70, radius_min_pixels=4,
                                stroked=True, get_line_color=[13, 27, 42, 255], line_width_min_pixels=1.5, pickable=False))
    if sel:
        layers.append(pdk.Layer("PolygonLayer", sel, id="selected", get_polygon="polygon", filled=False, stroked=True,
                                get_line_color=[255, 255, 255, 255], line_width_min_pixels=3, pickable=False))
    if home:
        layers.append(pdk.Layer("ScatterplotLayer", [home], id="home", get_position=["lon", "lat"],
                                get_fill_color=T.hex_rgb(T.AQUA) + [255], get_radius=90, radius_min_pixels=9, stroked=True,
                                get_line_color=[255, 255, 255, 255], line_width_min_pixels=2))
    text = dict(get_position=["lon", "lat"], get_text="label", get_size=12, get_color=[230, 237, 246, 255],
                get_alignment_baseline="'center'", background=True, get_background_color=[27, 38, 59, 225],
                get_border_color="border", get_border_width=1, background_padding=[7, 4, 7, 4], line_height=1.3,
                character_set="'auto'", font_family="'Helvetica Neue, Arial, sans-serif'")
    if labels:
        layers.append(pdk.Layer("TextLayer", labels, id="labels", get_text_anchor="'start'", get_pixel_offset=[14, 0], **text))
    if home:   # to the left of its pin, so it never sits on top of a hotspot label
        layers.append(pdk.Layer("TextLayer", [home], id="home_label", get_text_anchor="'end'", get_pixel_offset=[-16, 0], **text))
    if sel:
        view = pdk.ViewState(latitude=sel[0]["lat"], longitude=sel[0]["lon"], zoom=13.4, pitch=0)
    else:
        lats = [r["lat"] for r in rows]
        lons = [r["lon"] for r in rows]
        view = pdk.ViewState(latitude=(min(lats) + max(lats)) / 2, longitude=(min(lons) + max(lons)) / 2, zoom=11.0)
    return pdk.Deck(layers=layers, initial_view_state=view, tooltip=TOOLTIP, map_style="dark", map_provider="carto")


def map_labels(rows: List[Dict], measure: str, alerts: Optional[pd.DataFrame], n: int = 5) -> List[Dict]:
    """Callouts for the top areas: place name, the measure, and how many alerts were recorded there."""
    m = MEASURES[measure]
    counts = alerts["tile_id"].value_counts().to_dict() if alerts is not None and len(alerts) and "tile_id" in alerts else {}
    top = sorted([r for r in rows if r.get(m["prop"]) is not None], key=lambda r: -r[m["prop"]])[:n]
    out = []
    for r in top:
        name = r["place"].replace("near ", "").replace("around ", "")
        k = counts.get(r["h3_index"], 0)
        out.append({"lat": r["lat"], "lon": r["lon"], "border": r["color"][:3] + [255],
                    "label": f"{name}\n{r['value_txt']} · {k} alert{'s' if k != 1 else ''} recorded"})
    return out


def _hotspots_chart(rows: List[Dict], measure: str) -> go.Figure:
    m = MEASURES[measure]
    top = sorted([r for r in rows if r.get(m["prop"]) is not None], key=lambda r: -r[m["prop"]])[:8][::-1]
    labels, seen = [], {}
    for r in top[::-1]:
        base = r["place"].replace("near ", "").replace("around ", "")
        seen[base] = seen.get(base, 0) + 1
        labels.append(base if seen[base] == 1 else f"{base} ({seen[base]})")
    labels = labels[::-1]
    fig = go.Figure(go.Bar(x=[r[m["prop"]] for r in top], y=labels, orientation="h",
                           marker=dict(color=[f"rgba({c[0]},{c[1]},{c[2]},1)" for c in (r["color"] for r in top)],
                                       line=dict(color=T.BG, width=2), cornerradius=4),
                           text=[r["value_txt"] for r in top], textposition="outside", cliponaxis=False,
                           hovertemplate="%{y}<br>%{text}<extra></extra>"))
    fig.update_layout(height=320, margin=dict(l=10, r=60, t=10, b=10), hovermode="closest", showlegend=False,
                      xaxis=dict(visible=False), yaxis=dict(tickfont=dict(size=12)))
    return fig


# ------------------------------------------------------------------ region panel
def _region_panel(src, tile: str, rows: List[Dict], measure: str, alerts: Optional[pd.DataFrame]) -> None:
    p = src.region(tile)
    row = next((r for r in rows if r["h3_index"] == tile), None)
    place = row["place"] if row else "this area"
    T.section(f"Area analysis: {place}", "📍")
    if not p:
        st.info("Not enough data in this area to analyse it while keeping people anonymous. Pick a busier tile.")
        return
    r, c = p["region"], p["city"]
    st.caption(f"Tile {tile} (about 0.7 km²). All numbers are estimates from the readings taken here, compared with the whole city.")
    k = st.columns(5)
    fs, cfs = r.get("flagged_share") or 0, c.get("flagged_share") or 0
    tier = "HIGH" if cfs and fs >= 2 * cfs and fs > 0.02 else "WATCH" if cfs and fs >= 1.2 * cfs and fs > 0.01 else "NONE"
    T.kpi(k[0], "Unusual readings", f"{fs:.1%}", f"city {cfs:.1%}", T.TIERS[tier]["color"])
    T.kpi(k[1], "Avg heart rate", "–" if r.get("avg_hr") is None else f"{r['avg_hr']:.0f} bpm",
          "" if c.get("avg_hr") is None or r.get("avg_hr") is None else f"{r['avg_hr'] - c['avg_hr']:+.0f} vs city", delay=.05)
    T.kpi(k[2], "PM2.5", "–" if r.get("avg_pm25") is None else f"{r['avg_pm25']:.0f}",
          "" if c.get("avg_pm25") is None or r.get("avg_pm25") is None else f"µg/m³ · city {c['avg_pm25']:.0f}", delay=.1)
    T.kpi(k[3], "Temperature", "–" if r.get("avg_temp") is None else f"{r['avg_temp']:.1f} °C",
          "" if c.get("avg_temp") is None or r.get("avg_temp") is None else f"{r['avg_temp'] - c['avg_temp']:+.1f} vs city", delay=.15)
    T.kpi(k[4], "Data behind this", f"{r.get('windows', 0):,}", f"readings · {r.get('users', 0)} people", delay=.2)
    st.write("")
    T.html(f"<div style='margin-bottom:6px'>{T.pill(tier, {'HIGH': 'Hotspot', 'WATCH': 'Above city average', 'NONE': 'Typical for the city'}[tier])}</div>")
    T.story(ins.region_story(p, place), "Estimated analysis")

    left, right = st.columns([3, 2])
    with left:
        h = pd.DataFrame(p.get("hourly") or [])
        if len(h):
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=h["hour"], y=h["city_flagged_share"], name="Whole city", mode="lines",
                                     line=dict(color=T.MUTED, width=2, dash="dot")))
            fig.add_trace(go.Scatter(x=h["hour"], y=h["flagged_share"], name="This area", mode="lines+markers",
                                     line=dict(color=T.RED, width=2.5, shape="spline"), marker=dict(size=7),
                                     fill="tozeroy", fillcolor=T.rgba(T.RED, .12)))
            fig.update_layout(title="When are readings here unusual? (by hour of day)", height=300,
                              yaxis=dict(tickformat=".0%", title=None, rangemode="tozero"),
                              xaxis=dict(title="Hour of day (IST)", dtick=3))
            T.plot(fig, key=f"rg_hour_{tile}")
            T.how_to_read("The red line is the share of readings in this area that were unusual at each hour; the dotted line is the "
                          "same for the whole city. Gaps mean no readings at that hour.")
    with right:
        mix = p.get("activity_mix") or {}
        if mix:
            names = {"sleep": "Sleeping", "rest": "Resting", "light": "Light activity", "vigorous": "Exercise", "recovery": "Recovering"}
            colors = {"sleep": T.VIOLET, "rest": T.BLUE, "light": T.AQUA, "vigorous": T.ORANGE, "recovery": T.YELLOW}
            keys = sorted(mix, key=lambda s: -mix[s])
            fig = go.Figure(go.Pie(labels=[names.get(s, s) for s in keys], values=[mix[s] for s in keys], hole=.62,
                                   marker=dict(colors=[colors.get(s, T.MUTED) for s in keys], line=dict(color=T.BG, width=2)),
                                   textinfo="label+percent", sort=False))
            fig.update_layout(title="What people were doing here", height=300, showlegend=False, margin=dict(l=10, r=10, t=40, b=10))
            T.plot(fig, key=f"rg_mix_{tile}")
            T.how_to_read("Activity matters: an area where people mostly sleep (a home) is read differently from a gym or a commute route.")
    h = pd.DataFrame(p.get("hourly") or [])
    if len(h) and h["avg_pm25"].notna().any():
        fig = go.Figure(go.Bar(x=h["hour"], y=h["avg_pm25"], marker=dict(color=T.VIOLET, cornerradius=4, line=dict(color=T.BG, width=1)),
                               name="PM2.5", hovertemplate="%{x}:00 · %{y:.0f} µg/m³<extra></extra>"))
        fig.add_hline(y=ins.PM25_POOR, line=dict(color=T.WARN, dash="dash", width=1.5), annotation_text="poor air (55)",
                      annotation_position="top left")
        fig.update_layout(title="Air pollution here by hour of day", height=260, yaxis_title="PM2.5 µg/m³",
                          xaxis=dict(title="Hour of day (IST)", dtick=3), showlegend=False)
        T.plot(fig, key=f"rg_pm_{tile}")
    if alerts is not None and len(alerts) and "tile_id" in alerts:
        here = alerts[alerts["tile_id"] == tile]
        if len(here):
            st.markdown(f"**Alerts that started in this area ({len(here)})**")
            for a in here.sort_values("start", ascending=False).head(6).itertuples():
                T.html(f"<div class='ev-action'>{T.pill(a.tier)}<div><b>{T.e(ins.when(a.start))}</b>"
                       f"<span class='ev-muted'>{T.e(getattr(a, 'headline', '') or '')}</span></div></div>")


# ------------------------------------------------------------------ page
def _clear_region() -> None:
    st.session_state["region_pick"] = None
    st.session_state["region_select"] = None


def render(src) -> None:
    k = src.kpis()
    c = st.columns(4)
    T.kpi(c[0], "People monitored", k["users"], "synthetic cohort" if not src.live else "with data")
    T.kpi(c[1], "Alerts needing a look", k["actionable"], "lasting changes not explained by surroundings", T.WARN, .05)
    T.kpi(c[2], "Of which serious", k.get("high") or 0, "HIGH tier", T.CRITICAL, .1)
    T.kpi(c[3], "Explained by heat / air", k["info"], "informational only", T.BLUE, .15)

    T.section("City map", "🗺️")
    geo = src.heatmap()
    rows = tile_rows(geo)
    if not rows:
        st.info("No located readings yet, or not enough people per area to show it anonymously.")
        return
    measure = st.segmented_control("Colour areas by", list(MEASURES), default="Unusual readings", key="map_measure") or "Unusual readings"
    max_n = max(r["count"] for r in rows)
    ctl = st.columns([3, 2, 2])
    min_n = ctl[0].slider("Hide areas with fewer readings than", 0, int(min(500, max_n)), int(min(30, max_n)), 10,
                          help="Areas with only a handful of readings give unreliable numbers, so they are hidden.", key="map_min")
    shown = [r for r in rows if r["count"] >= min_n] or rows
    _colour(shown, measure)
    m = MEASURES[measure]

    alerts = None
    try:
        alerts = src.alerts(None, "WATCH", include_info=False)
    except Exception:
        alerts = None
    me = None
    people = src.users()
    if people:
        me = ctl[1].selectbox("Mark home of", people, key="map_me", help="Shows where this person usually sleeps.") \
            if len(people) > 1 else people[0]
    show_alerts = ctl[2].toggle("Show where alerts started", value=False, key="map_alerts",
                                help="Dots coloured by severity, at the place each alert began.")

    selected = st.session_state.get("region_pick")
    if selected and selected not in {r["h3_index"] for r in shown}:
        selected = None
    if st.session_state.get("region_select") != selected and "region_select" not in st.session_state:
        st.session_state["region_select"] = selected
    home = None
    ht = home_tile(src, me) if me else None
    if ht:
        lat, lon = h3.cell_to_latlng(ht)
        hrow = next((r for r in rows if r["h3_index"] == ht), None)
        extra = f"\n{hrow['value_txt']} here" if hrow and hrow.get("value_txt") else ""
        home = {"lat": lat, "lon": lon, "border": T.hex_rgb(T.AQUA) + [255],
                "label": f"⌂ {'You live' if src.live and not src.is_admin else me + ' lives'} here ({ins.place_name(lat, lon).replace('near ', '')}){extra}"}
    deck = city_deck(shown, selected, measure, alerts if show_alerts else None,
                     [] if selected else map_labels(shown, measure, alerts), home)
    event = st.pydeck_chart(deck, on_select="rerun", selection_mode="single-object", key="citymap", height=520)
    objs = ((event or {}).get("selection") or {}).get("objects") or {}
    picked = (objs.get("tiles") or [{}])[0].get("h3_index")
    if picked and picked != st.session_state.get("_map_last"):
        st.session_state["_map_last"] = picked
        st.session_state["region_pick"] = picked
        st.session_state["region_select"] = picked
        st.rerun()

    lg = st.columns([3, 2])
    with lg[0]:
        T.gradient_legend(m["ramp"], m["lo_txt"], m["hi_txt"], measure)
        if show_alerts:
            T.html("<div class='ev-legend' style='margin-top:6px'>" + "".join(T.pill(t) for t in ("WATCH", "ELEVATED", "HIGH")) + "</div>")
    T.how_to_read(m["explain"] + f" Readings come from {len(shown)} areas (outlined); the colour fades out around them to show "
                  "an estimate for the neighbourhood, and gets fainter where there is less data. Labels show the top areas and how many "
                  "alerts were recorded there; the green pin is where the chosen person usually sleeps. Click anywhere coloured to analyse it.")

    ranked = sorted(shown, key=lambda r: -(r.get(m["prop"]) or 0))
    opts = [r["h3_index"] for r in ranked]
    label = {r["h3_index"]: f"{r['place'][:1].upper()}{r['place'][1:]} · {r['value_txt']}" for r in ranked}
    b = st.columns([3, 1])
    if st.session_state.get("region_select") not in [None] + opts:
        st.session_state["region_select"] = None
    b[0].selectbox("Or choose an area to analyse (sorted by the selected measure)", [None] + opts,
                   format_func=lambda t: "— whole city —" if t is None else label[t], key="region_select",
                   on_change=lambda: st.session_state.update(region_pick=st.session_state["region_select"]))
    if selected:
        b[1].button("← Back to whole city", width="stretch", on_click=_clear_region)

    if selected:
        _region_panel(src, selected, shown, measure, alerts)
    else:
        left, right = st.columns([3, 2])
        with left:
            T.html(f"<div class='ev-section' style='font-size:1.05rem'>Top areas by {T.e(measure.lower())}</div>")
            T.plot(_hotspots_chart(shown, measure), key="hotspots")
        with right:
            fs = [r["flagged_share"] for r in shown]
            hot = [r for r in shown if r["flagged_share"] >= 2 * (sum(fs) / len(fs)) and r["flagged_share"] > 0.02]
            T.card("Reading the map", (
                f"<p>Each hexagon is a small area of the city. We combine every 5-minute reading taken there into one estimate. "
                f"<b>{len(hot)}</b> area{'s' if len(hot) != 1 else ''} stand{'s' if len(hot) == 1 else ''} out with at least twice the "
                f"average share of unusual readings.</p><p class='ev-muted'>The data is synthetic and most areas are one person's home "
                f"or route, so these are illustrations of the method, not public-health findings.</p>"), T.BLUE)
            if alerts is not None and len(alerts):
                st.markdown("**Latest alerts**")
                for a in alerts.head(5).itertuples():
                    T.html(f"<div class='ev-action'>{T.pill(a.tier)}<div><b>{T.e(a.user_id)} · {T.e(ins.when(a.start))}</b>"
                           f"<span class='ev-muted'>{T.e(getattr(a, 'headline', '') or '')}</span></div></div>")
