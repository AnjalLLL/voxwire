import http.client
import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

import pytest

from voxwire import VoxwireClient, VoxwireError
from voxwire.cli import main


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer k"
        self._send(200, {"session_id": "abc", "token": "t1", "prompt": body["system_prompt"]})

    def do_GET(self):
        if self.path.startswith("/api/sessions"):
            assert self.headers["Authorization"] == "Bearer k"
            self._send(200, {"active": [], "recent": [{"session_id": "abc"}], "path": self.path})
        elif self.path.startswith("/api/usage"):
            self._send(200, {"calls": 3, "minutes": 1.5, "path": self.path})
        elif self.path == "/api/session/abc/transcript":
            assert self.headers["Authorization"] == "Bearer k"
            self._send(200, {"session_id": "abc", "status": "ended",
                             "transcript": [{"role": "user", "text": "hi", "t": 1.0}], "path": self.path})
        elif self.path == "/api/session/abc/recording/user":
            assert self.headers["Authorization"] == "Bearer k"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"RIFF\x00\x01WAVE")  # not JSON
        elif self.path.startswith("/api/session/abc/recording/"):
            self._send(404, {"detail": "no recording"})
        elif self.path == "/api/session/non-json":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body>proxy login secret-token-marker</body></html>")
        elif self.path == "/api/session/invalid-utf8":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html>caf\xe9</html>")
        elif self.path == "/api/session/truncated-200":
            try:
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b'{"partial":')
                self.wfile.flush()
            except OSError:
                pass
        elif self.path == "/api/session/early-close":
            self.close_connection = True
        elif self.path == "/api/session/truncated-500":
            try:
                self.send_response(500)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b'{"detail":"bo')
                self.wfile.flush()
            except OSError:
                pass
        else:
            self._send(500, {"detail": "boom"})

    def _send(self, code, obj):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_create_session_adds_signaling_url(server):
    s = VoxwireClient(server, api_key="k").create_session("be nice")
    assert s["session_id"] == "abc" and s["prompt"] == "be nice"
    assert s["signaling_url"] == server.replace("http://", "ws://") + "/ws/signaling/abc?token=t1"


def test_errors_raise(server):
    with pytest.raises(VoxwireError, match="500") as e:
        VoxwireClient(server).health()
    assert e.value.status == 500 and e.value.retryable
    with pytest.raises(VoxwireError) as e:
        VoxwireClient("http://127.0.0.1:1").health()
    assert e.value.status is None and e.value.retryable


def test_call_posts_to_the_call_route_without_a_signaling_url(monkeypatch):
    vx = VoxwireClient("http://v.example.com", api_key="k")
    sent = []

    def fake(method, path, body=None, raw=False):
        sent.append((method, path, body))
        return {"session_id": "s1", "status": "waiting"}

    monkeypatch.setattr(vx, "_request", fake)
    out = vx.call("+15551234567", "Remind the patient.", record=True, metadata={"patient": "p1"})
    assert sent == [("POST", "/api/call", {"to": "+15551234567", "system_prompt": "Remind the patient.",
                                           "record": True, "metadata": {"patient": "p1"}})]
    assert out == {"session_id": "s1", "status": "waiting"}  # no signaling_url
    vx.call("+15551234567")
    assert sent[-1][2] == {"to": "+15551234567", "system_prompt": None}


def test_https_maps_to_wss():
    assert VoxwireClient("https://x.io/").signaling_url("1") == "wss://x.io/ws/signaling/1"


def test_list_sessions_and_usage(server):
    vx = VoxwireClient(server, api_key="k")
    assert vx.list_sessions(limit=5)["path"] == "/api/sessions?limit=5"
    assert vx.list_sessions()["recent"] == [{"session_id": "abc"}]
    assert vx.usage(days=7)["path"] == "/api/usage?days=7"
    assert vx.usage()["calls"] == 3


def test_cli_calls_and_usage(server, capsys):
    main(["calls", "--url", server, "--api-key", "k", "--limit", "5"])
    assert json.loads(capsys.readouterr().out)["path"] == "/api/sessions?limit=5"
    main(["usage", "--url", server, "--api-key", "k", "--days", "7"])
    assert json.loads(capsys.readouterr().out)["path"] == "/api/usage?days=7"
    main(["calls", "--url", server, "--api-key", "k"])
    assert json.loads(capsys.readouterr().out)["path"] == "/api/sessions?limit=50"
    main(["usage", "--url", server, "--api-key", "k"])
    assert json.loads(capsys.readouterr().out)["path"] == "/api/usage?days=30"


def test_get_transcript_and_cli(server, capsys):
    vx = VoxwireClient(server, api_key="k")
    out = vx.get_transcript("abc")
    assert out["path"] == "/api/session/abc/transcript"
    assert out["status"] == "ended"
    assert out["transcript"] == [{"role": "user", "text": "hi", "t": 1.0}]
    main(["transcript", "abc", "--url", server, "--api-key", "k"])
    assert json.loads(capsys.readouterr().out)["path"] == "/api/session/abc/transcript"


def test_get_recording_returns_the_bytes(server):
    assert VoxwireClient(server, api_key="k").get_recording("abc", "user") == b"RIFF\x00\x01WAVE"


def test_get_recording_errors_still_raise_voxwire_error(server):
    with pytest.raises(VoxwireError, match="404") as e:
        VoxwireClient(server, api_key="k").get_recording("abc", "ai")
    assert e.value.status == 404 and not e.value.retryable
    with pytest.raises(ValueError):
        VoxwireClient(server, api_key="k").get_recording("abc", "both")


def test_cli_recording_writes_the_file(server, tmp_path, capsys):
    out = tmp_path / "call.wav"
    main(["recording", "abc", "--side", "user", "--output", str(out), "--url", server, "--api-key", "k"])
    assert out.read_bytes() == b"RIFF\x00\x01WAVE"
    assert str(out) in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["recording", "abc", "--side", "ai", "--output", str(tmp_path / "x.wav"),
              "--url", server, "--api-key", "k"])
    assert e.value.code == 1
    assert not (tmp_path / "x.wav").exists()  # nothing written for a call with no recording


def test_cli_recording_reports_unwritable_output(server, tmp_path, capsys):
    out = tmp_path / "missing" / "call.wav"
    with pytest.raises(SystemExit) as error:
        main(["recording", "abc", "--side", "user", "--output", str(out),
              "--url", server, "--api-key", "k"])
    assert error.value.code == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert str(out) in captured.err
    assert "Traceback" not in captured.err
    assert not out.exists()


def test_room_methods_hit_the_right_routes(monkeypatch):
    c = VoxwireClient("https://v.example.com", api_key="k")
    calls = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return {"rooms": [], "signaling_path": "/ws/room/r1", "token": "t"}

    monkeypatch.setattr(c, "_request", fake)
    c.create_room("class", max_participants=30, metadata={"courseId": "c1"})
    c.list_rooms({"organizationId": "o 1"})
    tok = c.room_token("r1", "u1", is_moderator=True)
    c.mute_participant("r1", "u1")
    c.remove_participant("r1", "u1")
    c.revoke_identity("u1")
    c.add_agent("r1", "You tutor physics.", listen="always", provider="echo")
    c.remove_agent("r1")
    c.end_room("r1")
    c.update_session("s1", context="opened chapter 2")
    assert tok["signaling_url"] == "wss://v.example.com/ws/room/r1"
    assert [(m, p) for m, p, _ in calls] == [
        ("POST", "/api/room"), ("GET", "/api/rooms?metadata.organizationId=o%201"), ("POST", "/api/room/r1/token"),
        ("POST", "/api/room/r1/participants/u1/mute"), ("POST", "/api/room/r1/participants/u1/remove"),
        ("POST", "/api/identities/u1/revoke"),
        ("POST", "/api/room/r1/agent"), ("DELETE", "/api/room/r1/agent"), ("DELETE", "/api/room/r1"),
        ("PATCH", "/api/session/s1")]
    assert calls[2][2] == {"identity": "u1", "is_moderator": True}


def test_verify_signature_matches_server_signature():
    from voxwire import verify_signature
    from voxwire.services import webhooks

    body = b'{"event":"call.ended"}'
    secret = webhooks.SECRET.decode()
    header = webhooks.sign(body)

    assert verify_signature(body, header, secret) is True
    assert verify_signature(body + b" ", header, secret) is False
    assert verify_signature(body, header, "other") is False
    assert verify_signature(body, "", secret) is False
    assert verify_signature(body, "sha256=\u00e9", secret) is False
    assert verify_signature(body, "sha256=nothex", secret) is False


@pytest.mark.parametrize("mode", ["headers", "partial"])
def test_timeout_raises_retryable_voxwire_error(mode):
    release = threading.Event()

    class _StallHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if mode == "partial":
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b'{"partial":')
                    self.wfile.flush()
                except OSError:
                    pass
            release.wait(timeout=5)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StallHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(VoxwireError, match="timed out") as e:
            VoxwireClient(f"http://127.0.0.1:{srv.server_port}", timeout=0.2).health()
        assert e.value.status is None and e.value.retryable
        assert isinstance(e.value.__cause__, TimeoutError)
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("session_id,cause_type", [
    ("non-json", json.JSONDecodeError),
    ("invalid-utf8", UnicodeDecodeError),
])
def test_non_json_response_raises_voxwire_error(server, session_id, cause_type):
    with pytest.raises(VoxwireError, match="non-JSON") as e:
        VoxwireClient(server).get_session(session_id)
    assert e.value.status == 200 and not e.value.retryable
    assert isinstance(e.value.__cause__, cause_type)
    assert "<html>" not in str(e.value)
    assert "proxy login" not in str(e.value) and "secret-token-marker" not in str(e.value)


@pytest.mark.parametrize("session_id,cause_type", [
    ("truncated-200", http.client.IncompleteRead),
    ("early-close", http.client.RemoteDisconnected),
])
def test_incomplete_response_raises_retryable_voxwire_error(server, session_id, cause_type):
    with pytest.raises(VoxwireError, match="incomplete response") as e:
        VoxwireClient(server).get_session(session_id)
    assert e.value.status is None and e.value.retryable
    assert isinstance(e.value.__cause__, cause_type)


def test_http_500_partial_body_preserves_status_and_retryable(server):
    with pytest.raises(VoxwireError) as e:
        VoxwireClient(server).get_session("truncated-500")
    assert str(e.value) == "GET /api/session/truncated-500 failed: 500"
    assert e.value.status == 500 and e.value.retryable
    assert isinstance(e.value.__cause__, urllib.error.HTTPError)
