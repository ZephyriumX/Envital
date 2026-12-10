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


def _serve():
    """Run the real API on a free local port for the dashboard's live mode."""
    import socket
    import threading
    import time

    import uvicorn

    from backend.main import app
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    return server, f"http://127.0.0.1:{port}"


def test_dashboard_live_mode_new_user_without_data(monkeypatch):
    """A freshly registered user has no analysed windows yet: every tab must render guidance, not crash."""
    import uuid

    import requests
    monkeypatch.delenv("ENVITAL_API_URL", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    server, url = _serve()
    try:
        tok = requests.post(f"{url}/auth/register", json={"email": f"dash-{uuid.uuid4().hex[:8]}@example.com",
                                                         "password": "dash-user-pass-1"}, timeout=30).json()["access_token"]
        at = AppTest.from_file(APP, default_timeout=120).run()
        at.sidebar.radio[0].set_value("Live API").run()
        at.sidebar.text_input[0].set_value(url).run()      # still signed out: shows the sign-in form
        at.session_state["api_token"] = tok
        at.run()
        assert not at.exception, [e.message for e in at.exception]
        assert not at.error, [e.value for e in at.error]
        assert any("No analysed data yet" in i.value for i in at.info)
    finally:
        server.should_exit = True
