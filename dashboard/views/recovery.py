"""Recovery: one score per night, broken down into what helped and what hurt, with trends and tips."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from dashboard import insights as ins
from dashboard import theme as T
from dashboard.views.person import NO_DATA_HELP

BAND = {"low": ("Below your usual", T.SERIOUS, "ELEVATED"), "typical": ("About your usual", T.BLUE, "INFO"),
        "high": ("Better than your usual", T.GOOD, "NONE")}
HELPED, HURT = T.AQUA, T.ORANGE


def _gauge(score: float, avg7: float | None) -> go.Figure:
    band = ins.recovery_band(score)
    fig = go.Figure(go.Indicator(
        mode="gauge+number+delta" if avg7 is not None else "gauge+number", value=score,
        number=dict(font=dict(size=46, color=BAND[band][1]), valueformat=".0f"),
        delta=dict(reference=avg7, position="bottom", font=dict(size=15), increasing=dict(color=T.GOOD), decreasing=dict(color=T.SERIOUS), valueformat=".0f",
                   suffix=" vs 7-night avg") if avg7 is not None else None,
        gauge=dict(axis=dict(range=[0, 100], tickvals=[0, 35, 50, 65, 100], tickcolor=T.MUTED),
                   bar=dict(color=BAND[band][1], thickness=0.28), bgcolor=T.SURFACE_2, borderwidth=0,
                   steps=[dict(range=[0, 35], color=T.rgba(T.SERIOUS, .18)), dict(range=[35, 65], color=T.rgba(T.BLUE, .14)),
                          dict(range=[65, 100], color=T.rgba(T.GOOD, .18))],
                   threshold=dict(line=dict(color=T.TEXT, width=3), thickness=0.8, value=50))))
    fig.update_layout(height=280, margin=dict(l=30, r=30, t=30, b=10))
    return fig


def _waterfall(contribs, score) -> go.Figure:
    labels = ["Your typical night"] + [c["label"] for c in contribs] + ["Last night"]
    vals = [50] + [c["points"] for c in contribs] + [score]
    fig = go.Figure(go.Waterfall(
        x=labels, y=vals, measure=["absolute"] + ["relative"] * len(contribs) + ["total"],
        text=["50"] + [f"{c['points']:+.0f}" for c in contribs] + [f"{score:.0f}"], textposition="outside",
        connector=dict(line=dict(color=T.BORDER, width=1, dash="dot")),
        increasing=dict(marker=dict(color=HELPED)), decreasing=dict(marker=dict(color=HURT)),
        totals=dict(marker=dict(color=BAND[ins.recovery_band(score)][1])), cliponaxis=False))
    fig.update_layout(title="How last night's score was built", height=330, yaxis=dict(range=[0, 105], title="score"),
                      showlegend=False, hovermode="closest")
    return fig


def _factor_card(col, c, delay):
    z, pts = c["z"], c["points"]
    verdict, color = (("About usual", T.BLUE) if abs(pts) < 3 else ("Better than usual", HELPED) if pts > 0 else ("Worse than usual", HURT))
    pos = max(0.0, min(1.0, 0.5 + z / 6))       # -3 SD .. +3 SD -> 0 .. 1
    val, usual = ins._fmt_val(c["key"], c["value"]), ins._fmt_val(c["key"], c["usual"])
    unit = "" if c["key"] == "sleep" else c["unit"]
    col.markdown(
        f"<div class='ev-kpi' style='animation-delay:{delay:.2f}s;border-top:3px solid {color}'>"
        f"<div class='lbl'>{T.e(c['label'])} · counts {c['weight']:.0%}</div>"
        f"<div class='val'>{T.e(val)} <span style='font-size:.9rem;color:{T.MUTED}'>{T.e(unit)}</span></div>"
        f"<div class='sub'>usual {T.e(usual)} {T.e(unit)}</div>"
        f"<div style='position:relative;height:10px;margin:10px 0 4px 0;border-radius:6px;"
        f"background:linear-gradient(90deg,{T.rgba(HURT, .5)},{T.SURFACE_2} 50%,{T.rgba(HELPED, .5)})'>"
        f"<div style='position:absolute;left:calc({pos * 100:.0f}% - 6px);top:-3px;width:12px;height:16px;border-radius:4px;"
        f"background:{T.TEXT};box-shadow:0 0 0 2px {T.BG}'></div></div>"
        f"<div class='sub' style='display:flex;justify-content:space-between'><span>worse</span><span>usual</span><span>better</span></div>"
        f"<div style='color:{color};font-weight:700;margin-top:4px'>{T.e(verdict)} · {c['points']:+.0f} pts</div></div>",
        unsafe_allow_html=True)


def _component_series(ok: pd.DataFrame, key: str) -> pd.DataFrame:
    rows = []
    for r in ok.itertuples():
        comp = (r.components or {}).get(key) if isinstance(r.components, dict) else None
        if comp:
            rows.append({"night": r.night, "value": comp["value"], "usual": comp["usual"]})
    return pd.DataFrame(rows)


def render(src) -> None:
    users = src.users()
    if not users:
        st.info(NO_DATA_HELP)
        return
    u = st.selectbox("Person", users, key="rec_user") if len(users) > 1 else users[0]
    r = src.recovery(u)
    ok = r[r["status"] == "ok"].copy() if "status" in r else r
    if ok.empty:
        st.info("Not enough nights yet: recovery needs at least 3 nights of sleep data to learn your usual.")
        return
    ok["night"] = ok["night_of"].astype(str)
    ok = ok.sort_values("night").reset_index(drop=True)
    ok["avg7"] = ok["score"].rolling(7, min_periods=3).mean()

    T.how_to_read("Every morning you get a recovery score from 0 to 100 that compares last night's sleep signals with your own "
                  "recent nights. 50 is a typical night for you, above 65 is better than usual, below 35 is worse than usual. "
                  "It is not a comparison with other people.")
    nights = ok["night"].tolist()
    night = st.select_slider("Night to look at", options=nights, value=nights[-1], key="rec_night",
                             format_func=lambda n: pd.Timestamp(n).strftime("%a %d %b"))
    row = ok[ok["night"] == night].iloc[0]
    i = ok.index[ok["night"] == night][0]
    prev7 = ok.loc[max(0, i - 7):i - 1, "score"]
    avg7 = float(prev7.mean()) if len(prev7) >= 3 else None
    score = float(row["score"])
    band = ins.recovery_band(score)
    comps = row["components"] if isinstance(row["components"], dict) else {}
    contribs = ins.recovery_contributions(comps, score)

    left, right = st.columns([2, 3])
    with left:
        T.plot(_gauge(score, avg7), key="rec_gauge")
        T.html(f"<div style='text-align:center;margin-top:-6px'>{T.pill(BAND[band][2], BAND[band][0])}</div>")
    with right:
        T.status_banner(BAND[band][2], f"Night of {pd.Timestamp(night).strftime('%A %d %B')}: {score:.0f} / 100",
                        ins.recovery_story(score, contribs), BAND[band][0])
        T.actions(ins.recovery_tips(contribs, score))

    if contribs:
        T.section("The four things that make up the score", "🧩")
        cols = st.columns(len(contribs))
        for j, (col, c) in enumerate(zip(cols, contribs)):
            _factor_card(col, c, 0.06 * j)
        st.write("")
        T.plot(_waterfall(contribs, score), key="rec_wf")
        T.how_to_read("Start from 50 (a typical night for you). Green steps are signals that were better than usual and pushed the "
                      "score up; orange steps were worse and pulled it down. The last bar is the final score.")
        T.story(" ".join(ins.component_sentence(c) for c in contribs), "In plain words")
        notes = [x for x in (row.get("drivers") or []) if x] if isinstance(row.get("drivers"), list) else []
        if isinstance(row.get("env_note"), str):
            notes.append(row["env_note"])
        if notes:
            st.caption(" · ".join(notes))

    T.section("Your recovery over time", "📅")
    colors = [BAND[ins.recovery_band(s)][1] for s in ok["score"]]
    fig = go.Figure()
    for y0, y1, c in ((0, 35, T.SERIOUS), (35, 65, T.BLUE), (65, 100, T.GOOD)):
        fig.add_hrect(y0=y0, y1=y1, fillcolor=c, opacity=0.06, line_width=0)
    fig.add_trace(go.Bar(x=ok["night"], y=ok["score"], name="Nightly score", marker=dict(color=colors, cornerradius=4,
                         line=dict(color=[T.TEXT if n == night else T.BG for n in ok["night"]], width=[2.5 if n == night else 1 for n in ok["night"]])),
                         hovertemplate="%{x}<br>score %{y:.0f}<extra></extra>"))
    fig.add_trace(go.Scatter(x=ok["night"], y=ok["avg7"], name="7-night average", mode="lines",
                             line=dict(color=T.TEXT, width=2, shape="spline")))
    fig.add_hline(y=50, line=dict(color=T.MUTED, dash="dot", width=1), annotation_text="your typical (50)", annotation_position="top left")
    fig.update_layout(height=320, yaxis=dict(range=[0, 100], title="score"), xaxis=dict(type="category"), hovermode="x unified")
    T.plot(fig, key="rec_trend")
    T.html("<div class='ev-legend'>" + T.pill("NONE", "65+ better than usual") + T.pill("INFO", "35–65 about usual")
           + T.pill("ELEVATED", "under 35 below usual") + "</div>")
    T.how_to_read("Each bar is one night, coloured by band. The white line is the 7-night average, which shows the trend better "
                  "than any single night. Several orange nights in a row are worth paying attention to.")
    last7 = ok.tail(7)["score"]
    trend = ok["avg7"].dropna()
    trend_txt = ("" if len(trend) < 2 else
                 " Your 7-night average is rising." if trend.iloc[-1] > trend.iloc[max(0, len(trend) - 4)] + 3 else
                 " Your 7-night average is falling." if trend.iloc[-1] < trend.iloc[max(0, len(trend) - 4)] - 3 else
                 " Your 7-night average is steady.")
    T.story(f"Over the last {len(last7)} nights you had {int((last7 > 65).sum())} better-than-usual, {int(((last7 >= 35) & (last7 <= 65)).sum())} "
            f"typical and {int((last7 < 35).sum())} below-usual nights.{trend_txt}")

    c1, c2 = st.columns(2)
    sl = _component_series(ok, "sleep")
    with c1:
        if len(sl):
            fig = go.Figure(go.Bar(x=sl["night"], y=sl["value"] / 60, name="Sleep", marker=dict(color=T.VIOLET, cornerradius=4),
                                   hovertemplate="%{x}<br>%{y:.1f} h<extra></extra>"))
            fig.add_trace(go.Scatter(x=sl["night"], y=sl["usual"] / 60, name="Your usual", mode="lines",
                                     line=dict(color=T.TEXT, dash="dot", width=1.5)))
            fig.update_layout(title="Hours slept", height=280, yaxis_title="hours", xaxis=dict(type="category"))
            T.plot(fig, key="rec_sleep")
            T.how_to_read("Purple bars are hours of sleep each night; the dotted line is your usual. Short nights lower the score.")
    hv = _component_series(ok, "hrv")
    rh = _component_series(ok, "rhr")
    with c2:
        if len(hv):
            fig = go.Figure(go.Scatter(x=hv["night"], y=hv["value"], name="Sleep HRV", mode="lines+markers",
                                       line=dict(color=T.AQUA, width=2), marker=dict(size=7)))
            fig.add_trace(go.Scatter(x=hv["night"], y=hv["usual"], name="Your usual", mode="lines", line=dict(color=T.MUTED, dash="dot")))
            fig.update_layout(title="Sleep HRV (higher = better recovery)", height=280, yaxis_title="ms", xaxis=dict(type="category"))
            T.plot(fig, key="rec_hrv")
            T.how_to_read("HRV during sleep is the strongest recovery signal (40% of the score). Dots above the dotted line are good nights.")
    if len(rh):
        fig = go.Figure(go.Scatter(x=rh["night"], y=rh["value"], name="Sleeping heart rate", mode="lines+markers",
                                   line=dict(color=T.MAGENTA, width=2), marker=dict(size=7)))
        fig.add_trace(go.Scatter(x=rh["night"], y=rh["usual"], name="Your usual", mode="lines", line=dict(color=T.MUTED, dash="dot")))
        fig.update_layout(title="Sleeping heart rate (lower = more rested)", height=260, yaxis_title="bpm", xaxis=dict(type="category"))
        T.plot(fig, key="rec_rhr")
        T.how_to_read("A sleeping heart rate above your usual often follows alcohol, a late meal, dehydration, stress or an oncoming cold.")

    with st.expander("How the recovery score works"):
        steps = [("1", "We look only at your sleep", "Heart rate, HRV, blood oxygen and how long you slept, from the 5-minute windows marked as sleep."),
                 ("2", "Compare with your own recent nights", "Each signal is compared with your usual, so a naturally low HRV is not penalised."),
                 ("3", "Weight the signals", "HRV 40%, sleeping heart rate 30%, sleep duration 20%, blood oxygen 10%."),
                 ("4", "Turn it into 0–100", "50 means typical for you. The scale is curved so very unusual nights approach 0 or 100.")]
        T.html("".join(f"<div class='ev-action'><span class='ev-step' style='background:{T.BLUE}'>{n}</span><div><b>{T.e(t)}</b>"
                       f"<span class='ev-muted'>{T.e(x)}</span></div></div>" for n, t, x in steps))
        st.caption("Weights are transparent engineering choices, not clinically validated.")
