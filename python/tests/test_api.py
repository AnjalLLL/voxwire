import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voxwire.app import app
from voxwire.core import auth
from voxwire.core.config import settings
from voxwire.core.session_manager import make_token, sessions, verify_token
from voxwire.services.pion_client import PionClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "k1,k2")
    auth._hits.clear()
    return TestClient(app)


H = {"Authorization": "Bearer k1"}


def test_requires_api_key(client):
    assert client.post("/api/session", json={}).status_code == 401
    assert client.post("/api/session", json={}, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_session_lifecycle(client):
    r = client.post("/api/session", json={"system_prompt": "be brief", "metadata": {"user": 7}}, headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "waiting" and body["metadata"] == {"user": 7} and body["token"]
    assert sessions.get(body["session_id"]).system_prompt == "be brief"

    got = client.get(f"/api/session/{body['session_id']}", headers=H).json()
    assert got["status"] == "waiting"

    assert client.delete(f"/api/session/{body['session_id']}", headers=H).json() == {"ok": True}
    assert client.get(f"/api/session/{body['session_id']}", headers=H).json()["status"] == "ended"
    assert client.get("/api/session/missing", headers=H).status_code == 404


def test_list_sessions_excludes_expired_waiting_session(client):
    created = client.post("/api/session", json={}, headers=H)
    assert created.status_code == 200
    sid = created.json()["session_id"]
    sessions.get(sid).expires_at = time.time() - 1

    listed = client.get("/api/sessions", headers=H)
    assert listed.status_code == 200
    assert sid not in [session["session_id"] for session in listed.json()["active"]]


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_CREATE_PER_MINUTE", 2)
    codes = [client.post("/api/session", json={}, headers=H).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_rate_limit_sends_retry_after(client, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_CREATE_PER_MINUTE", 1)
    now = 1000.0
    monkeypatch.setattr(auth.time, "monotonic", lambda: now)
    assert client.post("/api/session", json={}, headers=H).status_code == 200
    now = 1059.2
    limited = client.post("/api/session", json={}, headers=H)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "1"
    now = 1030.2
    limited = client.post("/api/session", json={}, headers=H)
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "30"


def test_rate_limit_zero_is_safe_and_has_retry_after(client, monkeypatch):
    monkeypatch.setattr(settings, "SESSION_CREATE_PER_MINUTE", 0)
    limited = client.post("/api/session", json={}, headers=H)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1


def test_concurrent_call_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_CONCURRENT_CALLS", 0)
    assert client.post("/api/session", json={}, headers=H).status_code == 429


def test_dev_mode_without_keys(monkeypatch):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "")
    assert TestClient(app).post("/api/session", json={}).status_code == 200


def _ws_close_code(client, url):
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(url) as ws:
            ws.receive_text()
    return e.value.code


def test_ws_rejects_unknown_session_and_bad_token(client):
    assert _ws_close_code(client, "/ws/signaling/nope?token=x") == 4404
    sid = client.post("/api/session", json={}, headers=H).json()["session_id"]
    assert _ws_close_code(client, f"/ws/signaling/{sid}?token=bad") == 4401
    assert _ws_close_code(client, f"/ws/signaling/{sid}") == 4401


def test_tokens():
    exp = time.time() + 60
    tok = make_token("s1", exp)
    assert verify_token("s1", tok)
    assert not verify_token("s2", tok)
    assert not verify_token("s1", make_token("s1", time.time() - 1))
    assert not verify_token("s1", None) and not verify_token("s1", "garbage")


def test_health_and_metrics(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and "active_calls" in h and "pion_url" not in h
    assert "voxwire_calls_total" in client.get("/metrics").text


def test_ws_closes_fast_when_sfu_is_down(client, monkeypatch):
    monkeypatch.setattr(settings, "PION_GRPC_URL", "127.0.0.1:1")  # nothing listens here
    monkeypatch.setattr(settings, "SFU_TIMEOUT_SECONDS", 1.0)
    s = client.post("/api/session", json={}, headers=H).json()
    start = time.time()
    assert _ws_close_code(client, f"/ws/signaling/{s['session_id']}?token={s['token']}") == 1011
    assert time.time() - start < 5
    assert sessions.get(s["session_id"]).status == "ended"


def test_ws_skips_end_session_when_sfu_is_down(client, monkeypatch):
    ended = []

    async def create_session(self, session_id):
        raise ConnectionError("unreachable")

    async def end_session(self, session_id):
        ended.append(session_id)

    monkeypatch.setattr(PionClient, "create_session", create_session)
    monkeypatch.setattr(PionClient, "end_session", end_session)
    s = client.post("/api/session", json={}, headers=H).json()
    assert _ws_close_code(client, f"/ws/signaling/{s['session_id']}?token={s['token']}") == 1011
    assert ended == []
    assert sessions.get(s["session_id"]).status == "ended"


def test_lifespan_runs_startup_and_shutdown(monkeypatch, caplog):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "")
    monkeypatch.setattr(settings, "VOXWIRE_SECRET", "")
    with caplog.at_level("INFO", logger="voxwire.app"):
        with TestClient(app) as c:
            # startup has run once the client context is entered
            assert any("Starting Voxwire" in m for m in caplog.messages)
            assert any("API is OPEN" in m for m in caplog.messages)
            assert any("VOXWIRE_SECRET is empty" in m for m in caplog.messages)
            assert c.get("/api/health").status_code == 200
    # leaving the context runs the shutdown half of the lifespan without error


def test_lifespan_is_quiet_when_configured(monkeypatch, caplog):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "k1")
    monkeypatch.setattr(settings, "VOXWIRE_SECRET", "s3cret")
    with caplog.at_level("INFO", logger="voxwire.app"):
        with TestClient(app):
            pass
    assert any("Starting Voxwire" in m for m in caplog.messages)
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_no_deprecated_on_event_handlers():
    assert app.router.on_startup == []
    assert app.router.on_shutdown == []



def test_ready_reports_unreachable_sfu(client, monkeypatch):
    async def down(self, action, **fields):
        raise ConnectionError("no SFU")
    monkeypatch.setattr(PionClient, "room_control", down)
    r = client.get("/api/ready")
    assert r.status_code == 503 and r.json() == {"status": "sfu_unreachable", "sfus": 1, "sfus_up": 0}

    async def up(self, action, **fields):
        return {"rooms": 0}
    monkeypatch.setattr(PionClient, "room_control", up)
    assert client.get("/api/ready").json()["status"] == "ready"


def test_unexpected_errors_are_json(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(sessions, "active_count", boom)
    r = TestClient(app, raise_server_exceptions=False).get("/api/health")
    assert r.status_code == 500 and r.json()["code"] == "internal_error"


def test_sessions_and_usage_reject_non_positive_query_params(client, monkeypatch):
    for path in ("/api/sessions?limit=-1", "/api/sessions?limit=0", "/api/usage?days=-5", "/api/usage?days=0"):
        assert client.get(path, headers=H).status_code == 422

    recorded = []

    def recent(key, limit=50, metadata=None):
        recorded.append(("recent", limit))
        return []

    def usage(key, days=30, metadata=None):
        recorded.append(("usage", days))
        return {"calls": 0}

    monkeypatch.setattr("voxwire.api.sessions.store.recent", recent)
    monkeypatch.setattr("voxwire.api.sessions.store.usage", usage)
    assert client.get("/api/sessions?limit=1000", headers=H).status_code == 200
    assert client.get("/api/usage?days=1000", headers=H).status_code == 200
    assert recorded == [("recent", 500), ("usage", 365)]
