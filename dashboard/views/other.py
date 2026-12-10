"""Environment research, EvacuSense interface, evaluation and about pages."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from envital_core import DISCLAIMER

from dashboard import insights as ins
from dashboard import theme as T

RESULTS_DIR = Path(__file__).resolve().parents[2] / "docs" / "results"
ENV_COLORS = {"Temperature (°C)": T.ORANGE, "PM2.5 (µg/m³)": T.VIOLET, "AQI": T.MAGENTA, "Humidity (%)": T.BLUE}


def _strength(rho: float) -> str:
    a = abs(rho)
    return "no real" if a < 0.1 else "a weak" if a < 0.3 else "a moderate" if a < 0.5 else "a strong"


def environment(src) -> None:
    T.how_to_read("Does the environment change how bodies behave? For every person we compare how far their readings were from "
                  "their own normal with how much hotter or more polluted it was than usual for them at that time of day. "
                  "Only sleep and rest are used, so exercise doesn't confuse the picture.")
    a = src.association()
    if not a:
        st.info("No association results yet. They appear once enough people have data.")
        return
    t = a["table"]
    lag = st.segmented_control("Look at the body's reaction after", sorted(t["lag_min"].unique()), default=sorted(t["lag_min"].unique())[0],
                               format_func=lambda x: "the same time" if x == 0 else f"{x} minutes", key="env_lag")
    if lag is None:
        lag = sorted(t["lag_min"].unique())[0]
    tt = t[t["lag_min"] == lag].copy()

    k = st.columns(len(tt["environment"].unique()))
    for col, (env, g) in zip(k, tt.groupby("environment", sort=False)):
        best = g.loc[g["spearman_rho"].abs().idxmax()]
        T.kpi(col, env, f"{best['spearman_rho']:+.2f}", f"strongest link: {best['metric']}", ENV_COLORS.get(env, T.TEXT))

    fig = go.Figure()
    for env, g in tt.groupby("environment", sort=False):
        fig.add_trace(go.Scatter(
            x=g["spearman_rho"], y=g["metric"], mode="markers", name=env,
            marker=dict(size=13, color=ENV_COLORS.get(env), line=dict(color=T.BG, width=2)),
            error_x=dict(type="data", symmetric=False, array=g["rho_ci_hi"] - g["spearman_rho"],
                         arrayminus=g["spearman_rho"] - g["rho_ci_lo"], color=ENV_COLORS.get(env), thickness=2, width=0),
            hovertemplate="%{y}: ρ = %{x:.2f}<extra>" + env + "</extra>"))
    fig.add_vrect(x0=-0.1, x1=0.1, fillcolor=T.MUTED, opacity=0.08, line_width=0, annotation_text="no real link",
                  annotation_position="top")
    fig.add_vline(x=0, line=dict(color=T.MUTED, dash="dot"))
    fig.update_layout(title="How strongly each exposure goes with unusual readings", height=360, hovermode="closest",
                      xaxis=dict(title="correlation (right = more exposure, more unusual readings)", range=[-0.3, 0.8]),
                      yaxis=dict(title=None))
    T.plot(fig, key="env_dots")
    T.how_to_read("Each dot is one pair, for example temperature vs heart rate. Further right = a stronger link. The line through "
                  "the dot is the range we are fairly sure the true value is in; if it crosses the grey zone, the link may be nothing.")
    lines = []
    for r in tt.sort_values("spearman_rho", ascending=False).itertuples():
        if r.reliable and abs(r.spearman_rho) >= 0.1:
            lines.append(f"{r.environment.split(' (')[0]} shows {_strength(r.spearman_rho)} link with {r.metric}: "
                         f"on the most exposed quarter of times, readings were {r.q4_minus_q1_sd:.1f} standard deviations further "
                         f"from normal than on the least exposed quarter.")
    T.story(" ".join(lines[:4]) or "No reliable links at this delay.", "What this means")
    st.warning(a["caveat"])
    with st.expander("Full table and notes"):
        st.dataframe(tt[["environment", "metric", "n_windows", "spearman_rho", "rho_ci_lo", "rho_ci_hi", "q4_minus_q1_sd", "reliable", "reading"]],
                     hide_index=True, width="stretch")
        for n in a["notes"]:
            st.caption("• " + n)


def interop(src) -> None:
    T.how_to_read("EvacuSense is a separate evacuation-planning system. This page shows what Envital+ *could* send it: a list of "
                  "people with an active health alert so responders know who may need help first. It is an interface design only, "
                  "not a live connection, and the order is a hint, not a medical triage.")
    st.number_input("Count an alert as active if it ended within the last N minutes", 10, 1440, 120, 10, key="active_win")
    p = src.evacusense()
    people = p.get("people", [])
    k = st.columns(3)
    T.kpi(k[0], "People with an active alert", len(people), "", T.WARN if people else T.GOOD)
    T.kpi(k[1], "Integration status", str(p.get("integration_status", "–")).replace("_", " "), "contract only", T.BLUE, .05)
    T.kpi(k[2], "As of", str(p.get("as_of", "–"))[:16].replace("T", " "), "UTC", delay=.1)
    st.write("")
    if p.get("note") and not people:
        st.info(p["note"])
    for i, person in enumerate(sorted(people, key=lambda x: -(x.get("priority_hint") or 0))):
        tier = person.get("risk_tier") if person.get("risk_tier") in T.TIERS else "WATCH"
        inds = "".join(f"<li>{T.e(str(x.get('type', '')).replace('_', ' '))}: {T.e(x.get('observed'))} {T.e(x.get('unit', ''))} "
                       f"(usual {T.e(x.get('expected'))})</li>" for x in person.get("indicators", []))
        loc = person.get("last_known_location") or {}
        body = (f"<div style='display:flex;gap:10px;align-items:center;flex-wrap:wrap'>{T.pill(tier)}"
                f"<span class='ev-muted'>priority hint {T.e(person.get('priority_hint'))} · lasted {T.e(person.get('persisted_minutes'))} min"
                f" · confidence {T.e(person.get('confidence'))} · 📍 {T.e(ins.place_name(loc.get('lat'), loc.get('lon')))}</span></div>"
                f"<ul style='margin-top:8px'>{inds}</ul>")
        T.card(f"{i + 1}. {person.get('user_id', 'person')}", body, T.TIERS[tier]["color"], 0.05 * i)
    with st.expander("Raw payload (what would be sent)"):
        st.json(p)


def evaluation() -> None:
    f = RESULTS_DIR / "ablation.csv"
    if not f.exists():
        st.info("Run `python scripts/run_evaluation.py` to generate evaluation results.")
        return
    T.how_to_read("We built the detector step by step and measured each version on synthetic people with known, hidden health "
                  "events. A good detector finds most events (recall) while raising few false alarms per person per day.")
    t = pd.read_csv(f)
    t["short"] = t["variant"].str.extract(r"^([A-Z])\.")[0].fillna(t["variant"].str.slice(0, 2))
    t["name"] = t["variant"].str.replace(r"^[A-Z]\.\s*", "", regex=True)
    best = t.iloc[-1]
    k = st.columns(4)
    T.kpi(k[0], "Events found", f"{best['event_recall']:.0%}", f"final version ({best['short']})", T.GOOD)
    T.kpi(k[1], "False alarms", f"{best['false_alerts/user/day']:.2f}", "per person per day", T.WARN, .05)
    T.kpi(k[2], "Typical delay", f"{best['median_latency_min']:.0f} min", "from event start to alert", T.BLUE, .1)
    first = t.iloc[0]
    T.kpi(k[3], "Fewer false alarms", f"{first['false_alerts/user/day'] / max(best['false_alerts/user/day'], 1e-9):.0f}×",
          f"than simple thresholds ({first['short']})", T.AQUA, .15)
    st.write("")
    c1, c2 = st.columns(2)
    with c1:
        fig = go.Figure(go.Bar(x=t["short"], y=t["event_recall"], marker=dict(color=T.AQUA, cornerradius=4),
                               text=[f"{v:.0%}" for v in t["event_recall"]], textposition="outside", cliponaxis=False,
                               customdata=t["name"], hovertemplate="%{customdata}<br>%{y:.0%}<extra></extra>"))
        fig.update_layout(title="Share of real events found (higher is better)", height=300, yaxis=dict(tickformat=".0%", range=[0, 1.12]),
                          hovermode="closest")
        T.plot(fig, key="ev_recall")
    with c2:
        fig = go.Figure(go.Bar(x=t["short"], y=t["false_alerts/user/day"], marker=dict(color=T.ORANGE, cornerradius=4),
                               text=[f"{v:.2f}" for v in t["false_alerts/user/day"]], textposition="outside", cliponaxis=False,
                               customdata=t["name"], hovertemplate="%{customdata}<br>%{y:.2f}<extra></extra>"))
        fig.update_layout(title="False alarms per person per day (lower is better)", height=300, hovermode="closest")
        T.plot(fig, key="ev_false")
    T.html("".join(f"<div class='ev-action'><span class='ev-step' style='background:{T.BLUE}'>{T.e(r.short)}</span>"
                   f"<div><span class='ev-muted'>{T.e(r.name)}</span></div></div>" for r in t.itertuples()))
    T.story("Simple fixed thresholds miss many events and cry wolf often. Comparing each person with their own baseline finds "
            "almost everything but raises many false alarms; adding persistence and adjusting for heat and air removes most of "
            "those while keeping recall high.", "What this means")
    st.caption("Held-out synthetic test seeds (never used for tuning). These numbers describe behaviour under the simulator's "
               "assumptions, not clinical performance.")
    with st.expander("Full results table and write-up"):
        st.dataframe(t[["variant", "event_recall", "median_latency_min", "false_alerts/user/day", "window_precision", "window_recall", "window_f1"]].round(3),
                     hide_index=True, width="stretch")
        md = RESULTS_DIR / "SUMMARY.md"
        if md.exists():
            st.markdown(md.read_text())


def about() -> None:
    T.card("What Envital+ does", "<p>It combines wearable readings (heart rate, HRV, blood oxygen, sleep, activity) with the "
           "environment around you (temperature, humidity, PM2.5, AQI) to spot <b>lasting changes from your own normal</b> that the "
           "surroundings do not explain, and tells you about them in plain words.</p>", T.BLUE)
    steps = [("Clean", "Drop impossible readings and fill short gaps."),
             ("Group", "Bundle readings into 5-minute windows and label the activity (sleep, rest, exercise)."),
             ("Learn your normal", "A personal baseline per activity and time of day, from your own first days."),
             ("Adjust for surroundings", "Learn how heat and pollution move your readings and remove that part."),
             ("Score", "One 'how unusual' number per window, plus a second detector for combined changes."),
             ("Wait for persistence", "Only a change that lasts (N of M windows) becomes an alert."),
             ("Explain", "Severity, plain-language explanation, confidence and suggested next steps.")]
    cols = st.columns(len(steps))
    colors = [T.BLUE, T.ORANGE, T.AQUA, T.YELLOW, T.MAGENTA, T.GREEN, T.VIOLET]
    for i, (col, (title, text)) in enumerate(zip(cols, steps)):
        col.markdown(f"<div class='ev-kpi' style='animation-delay:{0.07 * i:.2f}s;border-top:3px solid {colors[i]}'>"
                     f"<span class='ev-step' style='background:{colors[i]}'>{i + 1}</span><div style='font-weight:700;margin-top:6px'>"
                     f"{T.e(title)}</div><div class='sub'>{T.e(text)}</div></div>", unsafe_allow_html=True)
    st.write("")
    c1, c2 = st.columns(2)
    with c1:
        T.card("Guardrails", "<ul><li>Never diagnoses.</li><li>A single odd reading never alerts.</li><li>Every alert carries "
               "confidence and context.</li><li>Changes explained by heat or air are shown as information only.</li>"
               "<li>A hard safety floor for low blood oxygen.</li><li>City maps hide areas with too few people.</li></ul>", T.GOOD)
    with c2:
        T.card("Limitations", "<ul><li>Demo data is synthetic.</li><li>Evaluation reflects the simulator's assumptions.</li>"
               "<li>Wearable SpO₂ is noisy.</li><li>Environment effects are associations, not causes.</li>"
               "<li>Confidence is a heuristic, not a calibrated probability.</li></ul>", T.WARN)
    st.info(DISCLAIMER)
