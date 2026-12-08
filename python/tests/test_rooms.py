import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voxwire.app import app
from voxwire.core import auth
from voxwire.core import rooms as rooms_mod
from voxwire.core.config import settings
from voxwire.core.rooms import make_room_token, rooms
from voxwire.core.session_manager import sessions
from voxwire.proto import sfu_pb2
from voxwire.services.pion_client import PionClient

H = {"Authorization": "Bearer k1"}


class FakeCall:
    """Stands in for the gRPC RoomSignal stream to the SFU."""

    def __init__(self):
        self.written, self.cancelled = [], False
        self.loop = asyncio.get_running_loop()
        self.q: asyncio.Queue = asyncio.Queue()

    async def write(self, m):
        self.written.append(json.loads(m.json))

    def cancel(self):
        self.cancelled = True
        self.q.put_nowait(None)

    def push(self, obj):  # from the test thread
        self.loop.call_soon_threadsafe(self.q.put_nowait, sfu_pb2.Json(json=json.dumps(obj)))

    def __aiter__(self):
        return self

    async def __anext__(self):
        m = await self.q.get()
        if m is None:
            raise StopAsyncIteration
        return m


@pytest.fixture
def sfu(monkeypatch):
    state = {"calls": [], "controls": []}

    def room_signal(self):
        call = FakeCall()
        state["calls"].append(call)
        return call

    async def room_control(self, action, **fields):
        state["controls"].append({"action": action, **fields})
        return {"ok": True}

    async def end_session(self, session_id):
        pass

    async def nothing(self, session_id):
        return
        yield

    async def stream_to(self, session_id, pcm_stream, rate):
        async for _ in pcm_stream:
            pass

    monkeypatch.setattr(PionClient, "room_signal", room_signal)
    monkeypatch.setattr(PionClient, "room_control", room_control)
    monkeypatch.setattr(PionClient, "end_session", end_session)
    monkeypatch.setattr(PionClient, "stream_audio_from_pion", nothing)
    monkeypatch.setattr(PionClient, "stream_audio_to_pion", stream_to)
    return state


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(rooms_mod.webhooks, "send_event", lambda url, name, data: got.append((name, data)))
    return got


@pytest.fixture
def client(monkeypatch, sfu, events):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "k1,k2,scoped:organizationId=org-a")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    auth._hits.clear()
    with TestClient(app) as c:
        yield c


def _room(client, **body):
    return client.post("/api/room", json=body, headers=H).json()


def _pass(client, room_id, identity, **body):
    return client.post(f"/api/room/{room_id}/token", json={"identity": identity, **body}, headers=H).json()["token"]


def _join(ws, token, protocol=1):
    ws.send_json({"type": "join", "token": token, "protocol": protocol})
    return ws.receive_json()


def _closed_with(client, url, token, protocol=1):
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(url) as ws:
            ws.send_json({"type": "join", "token": token, "protocol": protocol})
            ws.receive_json()
            ws.receive_json()
    return e.value.code


def test_room_crud_and_metadata_filter(client, events):
    r = _room(client, name="Physics 101", metadata={"organizationId": "o1", "courseId": "c1"})
    _room(client, metadata={"organizationId": "o2"})
    assert r["status"] == "active" and r["participants"] == []
    assert events[0][0] == "room.started"
    listed = client.get("/api/rooms?metadata.organizationId=o1", headers=H).json()["rooms"]
    assert [x["room_id"] for x in listed] == [r["room_id"]]
    assert client.get(f"/api/room/{r['room_id']}", headers={"Authorization": "Bearer k2"}).status_code == 404
    assert client.delete(f"/api/room/{r['room_id']}", headers=H).json() == {"ok": True}
    assert client.get(f"/api/room/{r['room_id']}", headers=H).json()["status"] == "ended"
    assert r["room_id"] not in [x["room_id"] for x in client.get("/api/rooms", headers=H).json()["rooms"]]


def test_join_relays_signaling_both_ways(client, sfu):
    r = _room(client)
    tok = _pass(client, r["room_id"], "u1", name="Asha", can_publish=False)
    with client.websocket_connect(f"/ws/room/{r['room_id']}") as ws:
        joined = _join(ws, tok)
        assert joined["type"] == "joined" and joined["participant"]["identity"] == "u1"
        assert joined["participant"]["name"] == "Asha" and joined["protocol"] == 1
        call = sfu["calls"][-1]
        assert call.written[0] == {"type": "join", "room": r["room_id"], "identity": "u1", "can_publish": False,
                                   "can_subscribe": True, "muted": False}
        ws.send_json({"type": "offer", "target": "pub", "sdp": "v=0"})
        call.push({"type": "answer", "target": "pub", "sdp": "v=0 answer"})
        assert ws.receive_json() == {"type": "answer", "target": "pub", "sdp": "v=0 answer"}
        assert call.written[1] == {"type": "offer", "target": "pub", "sdp": "v=0"}
        got = client.get(f"/api/room/{r['room_id']}", headers=H).json()
        assert [p["identity"] for p in got["participants"]] == ["u1"]
    time.sleep(0.1)
    assert call.cancelled
    assert client.get(f"/api/room/{r['room_id']}", headers=H).json()["participants"] == []


def test_participant_events_and_attendance_webhooks(client, events):
    r = _room(client)
    a, b = _pass(client, r["room_id"], "a"), _pass(client, r["room_id"], "b")
    with client.websocket_connect(f"/ws/room/{r['room_id']}") as wa:
        _join(wa, a)
        with client.websocket_connect(f"/ws/room/{r['room_id']}") as wb:
            joined = _join(wb, b)
            assert [p["identity"] for p in joined["participants"]] == ["a"]
            assert wa.receive_json()["type"] == "participant_joined"
            wb.send_json({"type": "mute", "muted": True})
            assert wa.receive_json() == {"type": "muted", "identity": "b", "by": "b"}
        assert wa.receive_json() == {"type": "participant_left", "identity": "b"}
    names = [e[0] for e in events]
    assert names.count("participant.joined") == 2
    left = [d for n, d in events if n == "participant.left" and d["participant"]["identity"] == "b"][0]
    assert left["duration_seconds"] >= 0 and left["room_id"] == r["room_id"]


def test_bad_passes_are_refused(client):
    r = _room(client)
    other = _room(client)
    url = f"/ws/room/{r['room_id']}"
    good = _pass(client, r["room_id"], "x")
    assert _closed_with(client, url, good[:-2] + "00") == 4401  # tampered
    assert _closed_with(client, url, _pass(client, other["room_id"], "x")) == 4401  # another room
    expired = make_room_token({"room": r["room_id"], "identity": "x", "name": "x", "pub": True, "sub": True,
                               "mod": False, "md": {}, "exp": int(time.time()) - 1, "jti": "j"})
    assert _closed_with(client, url, expired) == 4401
    assert _closed_with(client, url, good, protocol=99) == 4400
    assert _closed_with(client, "/ws/room/nope", good) == 4404
    assert client.post(f"/api/room/{r['room_id']}/token", json={"identity": "bad id"}, headers=H).status_code == 422


def test_room_full_and_server_limit(client, monkeypatch):
    r = _room(client, max_participants=1)
    url = f"/ws/room/{r['room_id']}"
    with client.websocket_connect(url) as ws:
        _join(ws, _pass(client, r["room_id"], "a"))
        assert _closed_with(client, url, _pass(client, r["room_id"], "b")) == 4430
        r2 = _room(client)
        monkeypatch.setattr(settings, "MAX_ROOM_PARTICIPANTS", 1)
        assert _closed_with(client, f"/ws/room/{r2['room_id']}", _pass(client, r2["room_id"], "c")) == 4431


def test_same_identity_replaces_first_connection(client):
    r = _room(client)
    tok = _pass(client, r["room_id"], "dup")
    with client.websocket_connect(f"/ws/room/{r['room_id']}") as first:
        _join(first, tok)
        with client.websocket_connect(f"/ws/room/{r['room_id']}") as second:
            assert _join(second, tok)["type"] == "joined"
            with pytest.raises(WebSocketDisconnect) as e:
                first.receive_json()
            assert e.value.code == 4001
            assert len(client.get(f"/api/room/{r['room_id']}", headers=H).json()["participants"]) == 1


def test_moderation(client, sfu):
    r = _room(client)
    rid = r["room_id"]
    teacher, kid = _pass(client, rid, "teacher", is_moderator=True), _pass(client, rid, "kid")
    with client.websocket_connect(f"/ws/room/{rid}") as wt:
        _join(wt, teacher)
        with client.websocket_connect(f"/ws/room/{rid}") as wk:
            _join(wk, kid)
            wt.receive_json()  # participant_joined
            wk.send_json({"type": "mute_participant", "identity": "teacher"})
            assert wk.receive_json()["type"] == "error"
            wt.send_json({"type": "mute_participant", "identity": "kid", "muted": True})
            assert wk.receive_json() == {"type": "muted", "identity": "kid", "by": "moderator"}
            assert {"action": "server_mute", "room": rid, "identity": "kid", "muted": True} in sfu["controls"]
            room = client.get(f"/api/room/{rid}", headers=H).json()
            assert [p for p in room["participants"] if p["identity"] == "kid"][0]["muted_by_moderator"]
            assert client.post(f"/api/room/{rid}/participants/kid/remove", headers=H).json() == {"ok": True}
            assert wk.receive_json() == {"type": "removed"}
            with pytest.raises(WebSocketDisconnect) as e:
                wk.receive_json()
            assert e.value.code == 4403
        assert _closed_with(client, f"/ws/room/{rid}", kid) == 4403  # the old pass is revoked
        with client.websocket_connect(f"/ws/room/{rid}") as again:  # a new pass works, still muted
            joined = _join(again, _pass(client, rid, "kid"))
            assert joined["participant"]["muted_by_moderator"]
            assert sfu["calls"][-1].written[0]["muted"] is True
        assert client.post(f"/api/room/{rid}/participants/ghost/mute", headers=H).status_code == 404


def test_deleting_a_room_ends_it_for_everyone(client):
    r = _room(client)
    with client.websocket_connect(f"/ws/room/{r['room_id']}") as ws:
        _join(ws, _pass(client, r["room_id"], "a"))
        client.delete(f"/api/room/{r['room_id']}", headers=H)
        assert ws.receive_json() == {"type": "room_ended", "reason": "api"}
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4000


def test_empty_room_ends_after_timeout(client, events):
    r = _room(client, empty_timeout_seconds=10)
    room = rooms.get(r["room_id"])
    room.empty_timeout_seconds = 0.05
    with client.websocket_connect(f"/ws/room/{r['room_id']}") as ws:
        _join(ws, _pass(client, r["room_id"], "a"))
    time.sleep(0.3)
    assert room.status == "ended" and room.end_reason == "empty"
    assert any(n == "room.ended" for n, _ in events)


def test_agent_joins_hears_push_to_talk_and_labels_speakers(client, sfu):
    r = _room(client, metadata={"courseId": "c1"})
    rid = r["room_id"]
    with client.websocket_connect(f"/ws/room/{rid}") as ws:
        _join(ws, _pass(client, rid, "kid"))
        res = client.post(f"/api/room/{rid}/agent", json={"provider": "echo", "identity": "tutor", "name": "Tutor"},
                          headers=H)
        assert res.status_code == 200, res.text
        agent = res.json()
        assert agent["metadata"] == {"courseId": "c1", "room_id": rid} and agent["listen"] == "push_to_talk"
        assert ws.receive_json()["participant"]["is_agent"] is True
        add = [c for c in sfu["controls"] if c["action"] == "add_agent"][0]
        assert add["listen_all"] is False and add["identity"] == "tutor"
        assert client.post(f"/api/room/{rid}/agent", json={"provider": "echo"}, headers=H).status_code == 409

        ws.send_json({"type": "agent_talk", "active": True})
        time.sleep(0.1)
        assert {"action": "agent_listen", "room": rid, "identity": "kid", "active": True} in sfu["controls"]
        s = sessions.get(agent["session_id"])
        assert s.speaker == "kid"

        live_ws, s.ws = s.ws, None  # captions are pushed from the app's loop; here only check labels
        sessions.add_transcript(s, "user", "What is gravity?")
        sessions.add_transcript(s, "ai", "A force.")
        s.ws = live_ws
        assert s.transcript[0]["identity"] == "kid" and s.transcript[1]["identity"] == "tutor"

        assert client.delete(f"/api/room/{rid}/agent", headers=H).json() == {"ok": True}
        assert sessions.get(agent["session_id"]).status == "ended"
        assert client.get(f"/api/room/{rid}", headers=H).json()["agent_session_id"] is None


def test_scoped_keys(client):
    scoped = {"Authorization": "Bearer scoped"}
    r = client.post("/api/room", json={}, headers=scoped).json()
    assert r["metadata"] == {"organizationId": "org-a"}
    assert client.post("/api/room", json={"metadata": {"organizationId": "org-b"}}, headers=scoped).status_code == 403
    s = client.post("/api/session", json={"metadata": {"userId": "u"}}, headers=scoped).json()
    assert s["metadata"] == {"userId": "u", "organizationId": "org-a"}
    assert client.post("/api/session", json={"metadata": {"organizationId": "x"}}, headers=scoped).status_code == 403
    assert client.get(f"/api/room/{r['room_id']}", headers=H).status_code == 404  # other keys can't see it


def test_patch_session(client):
    s = client.post("/api/session", json={"metadata": {"a": 1}}, headers=H).json()
    sid = s["session_id"]
    assert client.patch(f"/api/session/{sid}", json={"context": "page 4"}, headers=H).status_code == 409
    got = client.patch(f"/api/session/{sid}", json={"metadata": {"b": 2}}, headers=H).json()
    assert got["metadata"] == {"a": 1, "b": 2}
    assert client.patch("/api/session/nope", json={}, headers=H).status_code == 404


def test_session_token_can_come_in_first_message(client, monkeypatch):
    seen = []

    async def create_session(self, session_id):
        seen.append(session_id)
        raise ConnectionError("stop here")

    monkeypatch.setattr(PionClient, "create_session", create_session)
    s = client.post("/api/session", json={}, headers=H).json()
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(f"/ws/signaling/{s['session_id']}") as ws:
            ws.send_json({"type": "auth", "token": s["token"]})
            ws.receive_json()
    assert e.value.code == 1011 and seen == [s["session_id"]]  # got past auth to the SFU
    s2 = client.post("/api/session", json={}, headers=H).json()
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(f"/ws/signaling/{s2['session_id']}") as ws:
            ws.send_json({"type": "auth", "token": "bad"})
            ws.receive_json()
    assert e.value.code == 4401


def test_metrics_include_rooms(client, monkeypatch):
    async def room_control(self, action, **fields):
        return {"rooms": 2, "participants": 5, "packets_received": 10, "packets_lost": 1, "bytes_received": 100,
                "bytes_sent": 300, "jitter_seconds": 0.01}
    monkeypatch.setattr(PionClient, "room_control", room_control)
    text = client.get("/metrics").text
    assert "voxwire_rooms " in text and "voxwire_room_participants " in text
    assert 'voxwire_sfu_packets_lost{sfu="localhost:50051"} 1' in text
    assert 'voxwire_sfu_up{sfu="localhost:50051"} 1' in text
