"""Envital+ dashboard (Streamlit).

Runs in two modes:
  * Demo snapshot (default): loads the pre-computed synthetic demo in ``data/demo`` - instant, no backend needed.
  * Live API: set ENVITAL_API_URL (or type it in the sidebar) to read from a running Envital+ backend.

RESEARCH PROTOTYPE - NOT A MEDICAL DEVICE.  Alerts describe unusual patterns relative to a person's own
baseline and context; they are not diagnoses.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from envital_core import DISCLAIMER

st.set_page_config(page_title="Envital+", page_icon="🫀", layout="wide", initial_sidebar_state="expanded")

from dashboard import theme as T  # noqa: E402  (after set_page_config)
from dashboard.sources import ApiSource, SnapshotSource  # noqa: E402
from dashboard.views import other, overview, person, recovery  # noqa: E402

DEMO_DIR = ROOT / "data" / "demo"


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


def _safe(page, *args):
    """One failing API call shouldn't take down the whole dashboard: show a readable message in that tab instead."""
    import requests
    try:
        page(*args)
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
    except Exception:   # keep the other tabs working; details go to the server log only
        logging.getLogger("envital.dashboard").exception("tab failed")
        st.error("Something went wrong drawing this tab. The other tabs still work; try a different person or period.")


TABS = [
    ("🗺️ City map", "Where in the city readings are unusual, polluted or hot. Click any area to zoom in and analyse it.", overview.render, True),
    ("🫀 Person", "One person's readings in plain words: what was off, where it happened and what to do.", person.render, True),
    ("🌙 Recovery", "How well the body recovered each night, and why.", recovery.render, True),
    ("🌫️ Environment", "How heat and air pollution go with changes in the body.", other.environment, True),
    ("🚑 EvacuSense", "What Envital+ could share with an evacuation system (design only).", other.interop, True),
    ("🧪 Evaluation", "How well the detector works on synthetic people with known events.", other.evaluation, False),
    ("ℹ️ About", "How it works, its guardrails and its limits.", other.about, False),
]


def main():
    T.inject_css()
    T.hero("🫀 Envital+", "Your body, your surroundings, in plain words. Wearable readings + heat and air quality, compared with "
                          "your own normal, never with other people.")
    src = get_source()
    st.sidebar.markdown("### Colour guide")
    st.sidebar.markdown("".join(f"<div style='margin:4px 0'>{T.pill(t)}</div>" for t in T.TIERS), unsafe_allow_html=True)
    st.sidebar.caption("Colours always come with a word and a symbol, so they never carry meaning on their own.")
    st.sidebar.info(DISCLAIMER)
    tabs = st.tabs([t[0] for t in TABS])
    for tab, (_, intro, page, needs_src) in zip(tabs, TABS):
        with tab:
            st.caption(intro)
            if needs_src:
                _safe(page, src)
            else:
                page()


main()
