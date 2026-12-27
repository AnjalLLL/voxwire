import base64
import hashlib
import hmac

import time

import pytest
from fastapi.testclient import TestClient

from voxwire.app import app
from voxwire.core import auth
from voxwire.core.config import settings
from voxwire.core.ice_config import get_ice_config
from voxwire.core.session_manager import sessions

A, B = {"Authorization": "Bearer ka"}, {"Authorization": "Bearer kb"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "ka,kb")
    auth._hits.clear()
    return TestClient(app)


def _ended_call(client, headers):
    sid = client.post("/api/session", json={"metadata": {"n": 1}}, headers=headers).json()["session_id"]
    s = sessions.get(sid)
    sessions.start(s, ws=None)
    sessions.add_transcript(s, "user", "hello")
    sessions.finish(s, "hangup")
    sessions._sessions.pop(sid)  # simulate a restart: only the call log remains
    return sid


def test_ended_calls_come_from_call_log(client):
    sid = _ended_call(client, A)
    got = client.get(f"/api/session/{sid}", headers=A).json()
    assert got["status"] == "ended" and got["end_reason"] == "hangup" and got["metadata"] == {"n": 1}
    assert client.get(f"/api/session/{sid}/transcript", headers=A).json()["transcript"][0]["text"] == "hello"
    assert sid in [c["session_id"] for c in client.get("/api/sessions", headers=A).json()["recent"]]


def test_keys_cannot_see_each_others_calls(client):
    sid = _ended_call(client, A)
    assert client.get(f"/api/session/{sid}", headers=B).status_code == 404
    assert sid not in [c["session_id"] for c in client.get("/api/sessions", headers=B).json()["recent"]]
    live = client.post("/api/session", json={}, headers=A).json()["session_id"]
    assert client.delete(f"/api/session/{live}", headers=B).status_code == 404
    assert client.delete(f"/api/session/{live}", headers=A).status_code == 200


def test_usage_counts_calls(client):
    before = client.get("/api/usage", headers=B).json()["calls"]
    _ended_call(client, B)
    u = client.get("/api/usage", headers=B).json()
    assert u["calls"] == before + 1 and u["per_day"] and "active_calls" in u


def test_usage_active_calls_are_only_the_callers_own(client):
    sid = client.post("/api/session", json={}, headers=A).json()["session_id"]
    sessions.start(sessions.get(sid), ws=None)
    assert client.get("/api/usage", headers=A).json()["active_calls"] == 1
    assert client.get("/api/usage", headers=B).json()["active_calls"] == 0
    # a filter must not change what a key sees
    assert client.get("/api/usage?metadata.x=1", headers=B).json()["active_calls"] == 0
    assert sessions.active_count() == 1  # the server-wide number is untouched


def test_sessions_list_leaves_out_an_expired_waiting_session(client):
    fresh = client.post("/api/session", json={}, headers=A).json()["session_id"]
    stale = client.post("/api/session", json={}, headers=A).json()["session_id"]
    sessions.get(stale).expires_at = time.time() - 1
    listed = [c["session_id"] for c in client.get("/api/sessions", headers=A).json()["active"]]
    assert fresh in listed and stale not in listed
    assert client.get(f"/api/session/{stale}", headers=A).status_code == 404


def test_session_returns_ice_servers(client):
    r = client.post("/api/session", json={}, headers=A).json()
    assert r["ice_servers"][0]["urls"].startswith("stun:")


def test_turn_rest_credentials(monkeypatch):
    monkeypatch.setattr(settings, "TURN_ENABLED", True)
    monkeypatch.setattr(settings, "TURN_URL", "turn:t.example.com:3478")
    monkeypatch.setattr(settings, "TURN_SECRET", "s3cret")
    turn = get_ice_config()["iceServers"][1]
    expected = base64.b64encode(hmac.new(b"s3cret", turn["username"].encode(), hashlib.sha1).digest()).decode()
    assert turn["credential"] == expected and turn["username"].endswith(":voxwire")


def _call_with(client, headers, metadata):
    sid = client.post("/api/session", json={"metadata": metadata}, headers=headers).json()["session_id"]
    s = sessions.get(sid)
    sessions.start(s, ws=None)
    sessions.finish(s, "hangup")
    return sid


def test_usage_and_sessions_filter_by_metadata(client):
    a = _call_with(client, A, {"organizationId": "org-a"})
    _call_with(client, A, {"organizationId": "org-b"})
    _call_with(client, A, {"organizationId": "org-b"})
    assert client.get("/api/usage?metadata.organizationId=org-a", headers=A).json()["calls"] == 1
    assert client.get("/api/usage?metadata.organizationId=org-b", headers=A).json()["calls"] == 2
    recent = client.get("/api/sessions?metadata.organizationId=org-a", headers=A).json()["recent"]
    assert [c["session_id"] for c in recent] == [a]
    assert client.get("/api/usage?metadata.bad'key=x", headers=A).status_code == 422


def test_session_options_are_validated_and_stored(client):
    r = client.post("/api/session", json={"language": "ne-NP", "max_seconds": 60, "tool_timeout_seconds": 30},
                    headers=A).json()
    s = sessions.get(r["session_id"])
    assert (s.language, s.max_seconds, s.tool_timeout_seconds) == ("ne-NP", 60, 30)
    for bad in ({"language": "ne NP"}, {"max_seconds": 5}, {"tool_timeout_seconds": 0}):
        assert client.post("/api/session", json=bad, headers=A).status_code == 422


def test_live_transcript_is_pushed_to_the_browser(client):
    import asyncio

    class WS:
        sent = []
        async def send_json(self, m): self.sent.append(m)

    async def run():
        sid = client.post("/api/session", json={}, headers=A).json()["session_id"]
        s = sessions.get(sid)
        sessions.start(s, ws=WS())
        sessions.add_transcript(s, "user", "Namaste")
        sessions.add_transcript(s, "user", " guru")
        sessions.add_transcript(s, "ai", "Hello")
        await asyncio.sleep(0)
        sessions.finish(s)

    asyncio.run(run())
    assert WS.sent == [
        {"type": "transcript", "role": "user", "text": "Namaste", "final": False},
        {"type": "transcript", "role": "user", "text": "Namaste guru", "final": False},
        {"type": "transcript", "role": "user", "text": "Namaste guru", "final": True},
        {"type": "transcript", "role": "ai", "text": "Hello", "final": False},
    ]


def test_callers_own_provider_key_is_used_but_never_stored_or_shown(client, monkeypatch):
    import json

    from voxwire.core import store
    from voxwire.services import providers
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    h = {"Authorization": "Bearer ka"}
    secret = "user-own-gemini-key-123"
    assert client.post("/api/session", json={"provider_api_key": secret}, headers=h).status_code == 422
    assert client.post("/api/session", json={"provider": "gemini"}, headers=h).status_code == 422  # no server key
    r = client.post("/api/session", json={"provider": "gemini", "provider_api_key": secret}, headers=h)
    assert r.status_code == 200 and r.json()["provider"] == "gemini" and secret not in r.text
    s = sessions.get(r.json()["session_id"])
    assert s.provider_api_key == secret and secret not in repr(s)
    assert secret not in client.get(f"/api/session/{s.id}", headers=h).text

    made = {}

    class Fake:
        def __init__(self, **kw):
            made.update(kw)
    monkeypatch.setitem(providers.PROVIDERS, "gemini", Fake)
    providers.make_ai_client(s.provider, api_key=s.provider_api_key, model=None)
    assert made["api_key"] == secret

    sessions.finish(s, "hangup")
    assert s.provider_api_key is None
    assert secret not in json.dumps(store.get(s.id, "ka"))
