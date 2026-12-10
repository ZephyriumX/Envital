"""Look and feel: colours, CSS (cards, animations), Plotly template and small HTML building blocks.

Every helper that puts text into HTML escapes it first, because some strings (alert text, user ids) come
from the API.
"""
from __future__ import annotations

from html import escape
from typing import Iterable, List, Optional, Sequence

import plotly.graph_objects as go
import plotly.io as pio
import streamlit as st

# ---------------------------------------------------------------- palette (dark mode)
BG, SURFACE, SURFACE_2, BORDER = "#0b1220", "#121b2d", "#18243b", "#243250"
TEXT, MUTED, FAINT = "#e6edf6", "#9fb0c8", "#6c7d96"
# categorical series, fixed order (validated dark-mode steps)
BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED = (
    "#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263")
# status colours: reserved for "how worried should I be", always shown with an icon and a word
GOOD, WARN, SERIOUS, CRITICAL = "#0aac23", "#fbb315", "#f18a59", "#dc3c3d"
INFO_C = BLUE

TIERS = {
    "NONE":     {"color": GOOD,     "icon": "✓", "label": "All normal"},
    "INFO":     {"color": INFO_C,   "icon": "i", "label": "Explained by surroundings"},
    "WATCH":    {"color": WARN,     "icon": "!", "label": "Worth watching"},
    "ELEVATED": {"color": SERIOUS,  "icon": "!!", "label": "Take it easy"},
    "HIGH":     {"color": CRITICAL, "icon": "!!!", "label": "Needs attention"},
}
TIER_RANK = {"NONE": 0, "INFO": 1, "WATCH": 2, "ELEVATED": 3, "HIGH": 4}

# sequential ramps for the map: dim (low) -> bright (high) on the dark basemap, one hue each
RAMPS = {
    "red":    ["#2a3650", "#4a3552", "#7a3048", "#b8343d", "#e5484a", "#ff8f80"],   # calm slate -> hot red
    "violet": ["#231d47", "#3b2f7a", "#5641b8", "#7d68e6", "#a898f2", "#d2c9fb"],
    "orange": ["#3a2210", "#6b3a14", "#a5551a", "#e76624", "#f3955b", "#ffc497"],
    "magenta": ["#3a1426", "#6b1f43", "#a52a63", "#e24d8b", "#ef86b0", "#f9bfd6"],
    "blue":   ["#0e2547", "#123d7a", "#1a5bb3", "#338ced", "#78b4f5", "#bcdcfd"],
    "aqua":   ["#0b3029", "#0d5046", "#0b7a67", "#00a888", "#4dcdb0", "#a3ead8"],
}


def hex_rgb(h: str) -> List[int]:
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def ramp_color(ramp: Sequence[str], t: float, alpha: int = 210) -> List[int]:
    """Interpolate a ramp at t in [0, 1] -> [r, g, b, a]."""
    t = 0.0 if t != t else min(1.0, max(0.0, t))     # NaN -> 0
    pos = t * (len(ramp) - 1)
    i = min(int(pos), len(ramp) - 2)
    f = pos - i
    a, b = hex_rgb(ramp[i]), hex_rgb(ramp[i + 1])
    return [round(a[k] + (b[k] - a[k]) * f) for k in range(3)] + [alpha]


def rgba(h: str, a: float) -> str:
    r, g, b = hex_rgb(h)
    return f"rgba({r},{g},{b},{a})"


# ---------------------------------------------------------------- CSS
CSS = f"""
<style>
@keyframes fadeUp {{ from {{opacity:0; transform:translateY(8px)}} to {{opacity:1; transform:none}} }}
@keyframes pulse {{ 0% {{box-shadow:0 0 0 0 var(--pc)}} 70% {{box-shadow:0 0 0 12px transparent}} 100% {{box-shadow:0 0 0 0 transparent}} }}
@keyframes shimmer {{ 0% {{background-position:0% 50%}} 100% {{background-position:200% 50%}} }}
@keyframes grow {{ from {{width:0}} }}
.block-container {{ padding-top: 1.6rem; max-width: 1400px; }}
.ev-hero {{ background: linear-gradient(120deg, #11264a 0%, #1a1440 45%, #0f2f3a 100%); background-size:200% 200%;
  animation: shimmer 18s linear infinite alternate; border:1px solid {BORDER}; border-radius:18px; padding:22px 26px; margin-bottom:14px; }}
.ev-hero h1 {{ font-size:2.0rem; margin:0; letter-spacing:-0.02em; }}
.ev-hero p {{ color:{MUTED}; margin:6px 0 0 0; font-size:1.0rem; }}
.ev-card {{ background:{SURFACE}; border:1px solid {BORDER}; border-radius:14px; padding:16px 18px; margin-bottom:12px;
  animation: fadeUp .45s ease both; transition: transform .15s ease, border-color .15s ease; }}
.ev-card:hover {{ transform: translateY(-2px); border-color:#35507e; }}
.ev-card h4 {{ margin:0 0 6px 0; font-size:1.02rem; }}
.ev-card p, .ev-card li {{ color:{TEXT}; font-size:0.94rem; line-height:1.5; }}
.ev-muted {{ color:{MUTED}; font-size:0.88rem; }}
.ev-kpi {{ background:{SURFACE}; border:1px solid {BORDER}; border-radius:14px; padding:14px 16px; animation: fadeUp .45s ease both; height:100%; }}
.ev-kpi .lbl {{ color:{MUTED}; font-size:0.8rem; text-transform:uppercase; letter-spacing:.06em; }}
.ev-kpi .val {{ font-size:1.7rem; font-weight:700; margin-top:2px; }}
.ev-kpi .sub {{ color:{MUTED}; font-size:0.82rem; margin-top:2px; }}
.ev-pill {{ display:inline-flex; align-items:center; gap:6px; padding:3px 10px; border-radius:999px; font-size:0.8rem; font-weight:600;
  border:1px solid; white-space:nowrap; }}
.ev-pill .ic {{ font-weight:800; }}
.ev-status {{ display:flex; gap:18px; align-items:flex-start; border-radius:16px; padding:18px 20px; border:1px solid; animation: fadeUp .5s ease both; margin-bottom:14px; }}
.ev-dot {{ --pc: rgba(255,255,255,.4); width:18px; height:18px; border-radius:50%; margin-top:6px; flex:0 0 18px; animation: pulse 2s infinite; }}
.ev-status h3 {{ margin:0 0 4px 0; font-size:1.25rem; }}
.ev-status p {{ margin:0; color:{TEXT}; line-height:1.55; }}
.ev-action {{ display:flex; gap:12px; align-items:flex-start; padding:10px 12px; border-radius:12px; background:{SURFACE_2}; margin-bottom:8px;
  animation: fadeUp .45s ease both; }}
.ev-action .em {{ font-size:1.3rem; line-height:1.2; }}
.ev-action b {{ display:block; margin-bottom:2px; }}
.ev-bar {{ height:8px; background:{SURFACE_2}; border-radius:6px; overflow:hidden; }}
.ev-bar > div {{ height:100%; border-radius:6px; animation: grow .9s ease both; }}
.ev-legend {{ display:flex; align-items:center; gap:10px; font-size:0.82rem; color:{MUTED}; flex-wrap:wrap; }}
.ev-legend .grad {{ width:180px; height:10px; border-radius:6px; }}
.ev-how {{ border-left:3px solid {BLUE}; padding:8px 12px; background:{rgba(BLUE, .07)}; border-radius:0 10px 10px 0; color:{MUTED};
  font-size:0.88rem; margin:2px 0 10px 0; }}
.ev-story {{ border-left:3px solid {AQUA}; padding:8px 12px; background:{rgba(AQUA, .07)}; border-radius:0 10px 10px 0; font-size:0.93rem;
  margin:2px 0 18px 0; line-height:1.55; }}
.ev-section {{ font-size:1.25rem; font-weight:700; margin:18px 0 6px 0; letter-spacing:-0.01em; }}
.ev-step {{ display:inline-flex; align-items:center; justify-content:center; width:26px; height:26px; border-radius:50%; font-weight:700;
  font-size:.85rem; color:#0b1220; margin-right:8px; }}
div[data-testid="stTabs"] button[role="tab"] p {{ font-size:0.98rem; font-weight:600; }}
div[data-testid="stExpander"] {{ border-radius:12px; }}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


# ---------------------------------------------------------------- Plotly
def _template() -> go.layout.Template:
    t = go.layout.Template()
    t.layout = go.Layout(
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, system-ui, sans-serif", color=TEXT, size=13),
        colorway=[BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED],
        xaxis=dict(gridcolor="rgba(255,255,255,0.06)", zerolinecolor="rgba(255,255,255,0.12)", linecolor=BORDER, tickcolor=BORDER),
        yaxis=dict(gridcolor="rgba(255,255,255,0.06)", zerolinecolor="rgba(255,255,255,0.12)", linecolor=BORDER, tickcolor=BORDER),
        hoverlabel=dict(bgcolor=SURFACE_2, bordercolor=BORDER, font=dict(color=TEXT)),
        legend=dict(bgcolor="rgba(0,0,0,0)", orientation="h", y=1.02, yanchor="bottom", x=0),
        title=dict(y=0.98, yanchor="top", x=0.01, font=dict(size=15)),
        margin=dict(l=10, r=10, t=78, b=10), hovermode="x unified",
        transition=dict(duration=400, easing="cubic-in-out"),
    )
    return t


pio.templates["envital"] = _template()
pio.templates.default = "plotly_dark+envital"


def plot(fig: go.Figure, key: Optional[str] = None, height: Optional[int] = None) -> None:
    if height:
        fig.update_layout(height=height)
    st.plotly_chart(fig, width="stretch", key=key, theme=None, config={"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]})


# ---------------------------------------------------------------- HTML blocks
def html(s: str) -> None:
    st.markdown(s, unsafe_allow_html=True)


def e(s) -> str:
    return escape("" if s is None else str(s))


def hero(title: str, subtitle: str) -> None:
    html(f"<div class='ev-hero'><h1>{e(title)}</h1><p>{e(subtitle)}</p></div>")


def section(title: str, icon: str = "") -> None:
    html(f"<div class='ev-section'>{e(icon)} {e(title)}</div>")


def how_to_read(text: str) -> None:
    html(f"<div class='ev-how'><b>How to read this:</b> {e(text)}</div>")


def story(text: str, title: str = "What we see") -> None:
    html(f"<div class='ev-story'><b>{e(title)}:</b> {e(text)}</div>")


def pill(tier: str, text: Optional[str] = None) -> str:
    m = TIERS.get(tier, TIERS["NONE"])
    c = m["color"]
    return (f"<span class='ev-pill' style='color:{c};border-color:{rgba(c, .55)};background:{rgba(c, .12)}'>"
            f"<span class='ic'>{e(m['icon'])}</span>{e(text or m['label'])}</span>")


def kpi(col, label: str, value, sub: str = "", color: str = TEXT, delay: float = 0.0) -> None:
    col.markdown(f"<div class='ev-kpi' style='animation-delay:{delay:.2f}s'><div class='lbl'>{e(label)}</div>"
                 f"<div class='val' style='color:{color}'>{e(value)}</div><div class='sub'>{e(sub)}</div></div>",
                 unsafe_allow_html=True)


def card(title: str, body_html: str, accent: Optional[str] = None, delay: float = 0.0) -> None:
    """body_html must already be escaped (build it with e())."""
    border = f"border-left:4px solid {accent};" if accent else ""
    html(f"<div class='ev-card' style='{border}animation-delay:{delay:.2f}s'><h4>{e(title)}</h4>{body_html}</div>")


def status_banner(tier: str, title: str, text: str, pill_text: Optional[str] = None) -> None:
    c = TIERS.get(tier, TIERS["NONE"])["color"]
    html(f"<div class='ev-status' style='border-color:{rgba(c, .5)};background:{rgba(c, .09)}'>"
         f"<div class='ev-dot' style='background:{c};--pc:{rgba(c, .6)}'></div>"
         f"<div><div style='margin-bottom:6px'>{pill(tier, pill_text)}</div><h3>{e(title)}</h3><p>{e(text)}</p></div></div>")


def actions(items: Iterable[dict]) -> None:
    out = []
    for i, a in enumerate(items):
        out.append(f"<div class='ev-action' style='animation-delay:{0.08 * i:.2f}s'><div class='em'>{e(a['icon'])}</div>"
                   f"<div><b>{e(a['title'])}</b><span class='ev-muted'>{e(a['text'])}</span></div></div>")
    html("".join(out))


def bar(share: float, color: str) -> str:
    pct = max(0.0, min(1.0, share or 0.0)) * 100
    return f"<div class='ev-bar'><div style='width:{pct:.0f}%;background:{color}'></div></div>"


def gradient_legend(ramp: Sequence[str], lo: str, hi: str, title: str) -> None:
    grad = ", ".join(ramp)
    html(f"<div class='ev-legend'><b style='color:{TEXT}'>{e(title)}</b><span>{e(lo)}</span>"
         f"<div class='grad' style='background:linear-gradient(90deg,{grad})'></div><span>{e(hi)}</span></div>")

