from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "dashboard" / "app.py")


def test_dashboard_snapshot_renders(monkeypatch):
    monkeypatch.delenv("ENVITAL_API_URL", raising=False)
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception


def test_dashboard_live_mode_asks_to_sign_in(monkeypatch):
    monkeypatch.delenv("ENVITAL_API_URL", raising=False)
    at = AppTest.from_file(APP, default_timeout=120).run()
    at.sidebar.radio[0].set_value("Live API").run()
    assert not at.exception and any("Sign in" in i.value for i in at.info)
