import asyncio
import base64
import hashlib
import hmac
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS
from urllib.parse import urlencode

import aiohttp
import pytest
from fastapi.testclient import TestClient

from voxwire.api import telephony
from voxwire.app import app
from voxwire.core import auth
from voxwire.core.config import SECRET, settings
from voxwire.core.session_manager import Session, make_token, sessions
from voxwire.services import webhooks
from voxwire.services.audio_pipeline import AudioPipeline
from voxwire.services.gemini_client import CONTEXT_TOOL, EchoClient, GeminiLiveClient
from voxwire.services.openai_client import OpenAIRealtimeClient
from voxwire.services.providers import resolve_provider
from voxwire.services.twilio_bridge import TwilioBridge, stream_twiml, valid_signature
from voxwire.utils.audio_codec import is_silent

H = {"Authorization": "Bearer k1"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "VOXWIRE_API_KEYS", "k1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    auth._hits.clear()
    return TestClient(app)


# --- providers -------------------------------------------------------------

def test_resolve_provider(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk")
    monkeypatch.setattr(settings, "DEFAULT_PROVIDER", None)
    assert resolve_provider() == "openai"
    assert resolve_provider("gemini") == "openai"  # no gemini key -> fallback
    assert resolve_provider("echo") == "echo"
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    assert resolve_provider() == "echo"


def test_session_validation(client):
    assert client.post("/api/session", json={"provider": "openai"}, headers=H).status_code == 422
    tools = [{"name": "book", "description": "Book a slot", "parameters": {"type": "object"}}]
    assert client.post("/api/session", json={"tools": tools}, headers=H).status_code == 422
    r = client.post("/api/session", json={"tools": tools, "tool_webhook_url": "http://x"}, headers=H).json()
    assert r["provider"] == "echo"
    assert sessions.get(r["session_id"]).tools[0]["name"] == "book"
    assert client.post("/api/session", json={"record": True}, headers=H).status_code == 422  # no RECORDINGS_DIR


def test_transcript_merges_fragments(client):
    sid = client.post("/api/session", json={}, headers=H).json()["session_id"]
    s = sessions.get(sid)
    for role, text in [("user", "Hel"), ("user", "lo"), ("ai", "Hi!")]:
        sessions.add_transcript(s, role, text)
    t = client.get(f"/api/session/{sid}/transcript", headers=H).json()["transcript"]
    assert [(x["role"], x["text"]) for x in t] == [("user", "Hello"), ("ai", "Hi!")]


# --- webhooks --------------------------------------------------------------

class _Hook(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Hook.received.append((self.headers["X-Voxwire-Signature"], body))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"booked": True}).encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def hook_url():
    _Hook.received = []
    srv = HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_tool_call_is_signed_and_returns_result(hook_url):
    result = asyncio.run(webhooks.call_tool(hook_url, "s1", "book", {"day": "mon"}, {"courseId": "c1"}))
    assert result == {"booked": True}
    sig, body = _Hook.received[-1]
    assert sig == "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
    assert json.loads(body) == {"session_id": "s1", "tool": "book", "arguments": {"day": "mon"},
                                "metadata": {"courseId": "c1"}}


def test_tool_call_failure_goes_back_to_model():
    assert "error" in asyncio.run(webhooks.call_tool("http://127.0.0.1:1", "s1", "x", {}))


def test_call_events(hook_url):
    async def run():
        s = sessions.create(webhook_url=hook_url)
        sessions.start(s, ws=None)
        sessions.add_transcript(s, "user", "hi")
        sessions.finish(s, "hangup")
        await asyncio.gather(*webhooks._pending)
    asyncio.run(run())
    events = [json.loads(b)["event"] for _, b in _Hook.received]
    assert sorted(events) == ["call.ended", "call.started", "transcript.ready"]


# --- provider message handling --------------------------------------------

def test_gemini_handles_transcripts_and_tools():
    got, sent = [], []

    async def on_tool(name, args):
        return {"ok": name}

    async def run():
        c = GeminiLiveClient.__new__(GeminiLiveClient)
        c._response_queue, c.on_transcript, c.on_tool_call = asyncio.Queue(), lambda r, t: got.append((r, t)), on_tool
        async def _record(function_responses):
            sent.extend(function_responses)

        c.session = NS(send_tool_response=_record)
        sc = NS(interrupted=False, input_transcription=NS(text="hi"), output_transcription=NS(text="hello"))
        await c._handle(NS(data=b"\x00\x01", server_content=sc, tool_call=None))
        call = NS(id="c1", name="book", args={"a": 1})
        await c._handle(NS(data=None, server_content=None, tool_call=NS(function_calls=[call])))
        await asyncio.sleep(0.05)
        return await c._response_queue.get()

    audio = asyncio.run(run())
    assert audio == b"\x00\x01" and got == [("user", "hi"), ("ai", "hello")]
    assert sent[0].id == "c1" and sent[0].response == {"ok": "book"}


def test_gemini_looks_up_call_context_without_the_tool_webhook():
    sent, webhook = [], []

    async def on_tool(name, args):
        webhook.append(name)
        return {"ok": True}

    async def run():
        c = GeminiLiveClient(api_key="test-key", on_tool_call=on_tool)

        async def _record(function_responses):
            sent.extend(function_responses)

        c.session = NS(send_tool_response=_record)
        await c.add_context("page 4")
        await c.add_context("page 5")
        await c._run_tools([NS(id="1", name=CONTEXT_TOOL, args=None), NS(id="2", name="book", args={})])
        c.on_tool_call = None  # a call without tools can still look context up
        await c._handle(NS(data=None, server_content=None,
                           tool_call=NS(function_calls=[NS(id="3", name=CONTEXT_TOOL, args=None)])))
        await asyncio.sleep(0.05)

    asyncio.run(run())
    facts = {"facts_oldest_first": ["page 4", "page 5"]}
    assert [(r.id, r.response) for r in sent] == [("1", facts), ("2", {"ok": True}), ("3", facts)]
    assert webhook == ["book"]


def test_openai_handles_events():
    got, sent = [], []

    async def on_tool(name, args):
        return {"slot": args["day"]}

    async def run():
        c = OpenAIRealtimeClient(on_tool_call=on_tool, on_transcript=lambda r, t: got.append((r, t)))

        class WS:
            async def send(self, m):
                sent.append(json.loads(m))

        c.ws = WS()
        await c.handle({"type": "response.output_audio.delta", "delta": base64.b64encode(b"ab").decode()})
        await c.handle({"type": "conversation.item.input_audio_transcription.completed", "transcript": "yo"})
        await c.handle({"type": "response.output_audio_transcript.done", "transcript": "hey"})
        await c.handle({"type": "response.function_call_arguments.done", "name": "book",
                        "call_id": "c9", "arguments": '{"day": "tue"}'})
        await asyncio.sleep(0.05)
        return await c._queue.get()

    assert asyncio.run(run()) == b"ab"
    assert got == [("user", "yo"), ("ai", "hey")]
    assert sent[0]["item"] == {"type": "function_call_output", "call_id": "c9", "output": '{"slot": "tue"}'}
    assert sent[1] == {"type": "response.create"}


def test_openai_session_config_includes_tools():
    c = OpenAIRealtimeClient(tools=[{"name": "t", "description": "d", "parameters": {}}])
    cfg = c.session_config("be nice")["session"]
    assert cfg["instructions"] == "be nice" and cfg["tools"][0] == {"type": "function", "name": "t",
                                                                    "description": "d", "parameters": {}}


# --- recording -------------------------------------------------------------

class _Pion:
    async def stream_audio_from_pion(self, sid):
        yield b"\x01\x00" * 160
        await asyncio.sleep(3600)

    async def stream_audio_to_pion(self, sid, stream, rate):
        async for _ in stream:
            pass


def test_recording_writes_both_sides(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "RECORDINGS_DIR", str(tmp_path))

    async def run():
        p = AudioPipeline(Session("rec1", 0, record=True), _Pion(), ws=None, ai=EchoClient())
        task = asyncio.create_task(p.run())
        await asyncio.sleep(0.1)
        await p.stop()
        task.cancel()

    asyncio.run(run())
    for side in ("user", "ai"):
        with wave.open(str(tmp_path / f"rec1-{side}.wav")) as w:
            assert w.getnframes() == 160 and w.getframerate() == 16000


# --- Twilio ------------------------------------------------------------------

def test_twiml_escapes_and_signature(monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_URL", "https://v.example.com")
    monkeypatch.setattr(settings, "TWILIO_AUTH_TOKEN", "tok")
    xml = stream_twiml("abc", 'a"b')
    assert 'url="wss://v.example.com/twilio/stream/abc"' in xml and "value='a\"b'" in xml  # quoteattr picks safe quotes
    params = {"From": "+1555", "CallSid": "CA1"}
    sig = base64.b64encode(hmac.new(b"tok", b"https://v.example.com/x" + b"CallSidCA1From+1555", hashlib.sha1).digest())
    assert valid_signature("https://v.example.com/x", params, sig.decode())
    assert not valid_signature("https://v.example.com/x", params, "bad")


def test_twilio_inbound_and_media_echo(client, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_URL", "https://v.example.com")
    monkeypatch.setattr(settings, "TWILIO_AUTH_TOKEN", "tok")
    params = {"From": "+15550001", "To": "+15550002", "CallSid": "CA1"}
    data = "https://v.example.com/twilio/voice" + "".join(k + params[k] for k in sorted(params))
    sig = base64.b64encode(hmac.new(b"tok", data.encode(), hashlib.sha1).digest()).decode()
    body = urlencode(params)
    ctype = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.post("/twilio/voice", content=body, headers={**ctype, "X-Twilio-Signature": "x"}).status_code == 403
    r = client.post("/twilio/voice", content=body, headers={**ctype, "X-Twilio-Signature": sig})
    assert r.status_code == 200 and "<Stream" in r.text
    sid = r.text.split("/twilio/stream/")[1].split('"')[0]
    token = r.text.split('name="token" value="')[1].split('"')[0]

    with client.websocket_connect(f"/twilio/stream/{sid}") as ws:
        ws.send_text(json.dumps({"event": "connected"}))
        start = {"streamSid": "MZ1", "customParameters": {"token": token}}
        ws.send_text(json.dumps({"event": "start", "start": start}))
        ws.send_text(json.dumps({"event": "media", "media": {"payload": base64.b64encode(b"\xff" * 160).decode()}}))
        out = ws.receive_json()  # echo mode plays the caller back
        assert out["event"] == "media" and out["streamSid"] == "MZ1"
        assert len(base64.b64decode(out["media"]["payload"])) == 160
        ws.send_text(json.dumps({"event": "stop"}))
    s = sessions.get(sid)
    assert s.channel == "phone" and s.metadata["from"] == "+15550001"


def test_bridge_converts_rates():
    async def run():
        b = TwilioBridge(ws=None)
        b.feed(base64.b64encode(b"\xff" * 160).decode())
        b.close()
        return [c async for c in b.stream_audio_from_pion("s")]

    chunks = asyncio.run(run())
    assert len(chunks) == 1 and len(chunks[0]) == 160 * 2 * 2  # 8k ulaw -> 16k pcm16


def test_bridge_clear_playback_sends_clear_event():
    sent = []

    class WS:
        async def send_json(self, m):
            sent.append(m)

    async def run():
        b = TwilioBridge(WS())
        await b.clear_playback()  # no stream yet: nothing to clear
        b.stream_sid = "MZ1"
        await b.clear_playback()

    asyncio.run(run())
    assert sent == [{"event": "clear", "streamSid": "MZ1"}]


def test_gemini_interruption_clears_queue_and_notifies():
    calls = []

    async def on_interrupt():
        calls.append("interrupted")

    async def run():
        c = GeminiLiveClient.__new__(GeminiLiveClient)
        c._response_queue, c.on_transcript, c.on_tool_call, c.on_interrupt = asyncio.Queue(), None, None, on_interrupt
        await c._response_queue.put(b"stale")
        sc = NS(interrupted=True, input_transcription=None, output_transcription=None)
        await c._handle(NS(data=None, server_content=sc, tool_call=None))
        return c._response_queue.empty()

    assert asyncio.run(run()) is True
    assert calls == ["interrupted"]


def test_openai_speech_started_notifies_interruption():
    calls = []

    async def on_interrupt():
        calls.append("interrupted")

    async def run():
        c = OpenAIRealtimeClient(on_interrupt=on_interrupt)
        await c.handle({"type": "response.output_audio.delta", "delta": base64.b64encode(b"ab").decode()})
        await c.handle({"type": "input_audio_buffer.speech_started"})
        return c._queue.empty()

    assert asyncio.run(run()) is True
    assert calls == ["interrupted"]


def test_pipeline_clears_phone_playback_on_interruption():
    cleared = []

    class Phone:
        async def clear_playback(self):
            cleared.append(1)

    async def run():
        s = Session("s1", 0)
        await AudioPipeline(s, Phone(), None, ai=EchoClient())._interrupted()
        await AudioPipeline(s, object(), None, ai=EchoClient())._interrupted()  # e.g. the SFU: nothing to flush

    asyncio.run(run())
    assert cleared == [1]


def test_phone_endpoints_need_config(client, monkeypatch):
    monkeypatch.setattr(settings, "TWILIO_AUTH_TOKEN", "")
    assert client.post("/twilio/voice").status_code == 503
    assert client.post("/api/call", json={"to": "+15550001"}, headers=H).status_code == 503


@pytest.mark.parametrize("error", [aiohttp.ClientConnectionError("dns failed"), asyncio.TimeoutError()])
def test_outbound_call_network_error_is_502_and_dial_failed(client, monkeypatch, error):
    for name, value in [
        ("TWILIO_AUTH_TOKEN", "token"),
        ("TWILIO_ACCOUNT_SID", "AC-test"),
        ("TWILIO_FROM_NUMBER", "+15550002"),
        ("PUBLIC_URL", "https://voice.example.com"),
    ]:
        monkeypatch.setattr(settings, name, value)

    class FailingSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, *args, **kwargs):
            raise error

    monkeypatch.setattr(telephony.aiohttp, "ClientSession", FailingSession)
    before = {s.id for s in sessions.all()}
    r = client.post("/api/call", json={"to": "+15550001"}, headers=H)
    assert r.status_code == 502
    assert "could not reach Twilio" in r.json()["detail"]
    created = [s for s in sessions.all() if s.id not in before]
    assert len(created) == 1
    assert created[0].status == "ended"
    assert created[0].end_reason == "dial_failed"


@pytest.mark.parametrize("status", [200, 502])
def test_outbound_call_non_json_answer_is_502_and_dial_failed(client, monkeypatch, caplog, status):
    for name, value in [
        ("TWILIO_AUTH_TOKEN", "token"),
        ("TWILIO_ACCOUNT_SID", "AC-test"),
        ("TWILIO_FROM_NUMBER", "+15550002"),
        ("PUBLIC_URL", "https://voice.example.com"),
    ]:
        monkeypatch.setattr(settings, name, value)

    class HtmlResponse:
        def __init__(self):
            self.status = status

        async def json(self, content_type=None):
            return json.loads("<html>Bad gateway: secret-proxy-detail</html>")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class HtmlSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, *args, **kwargs):
            return HtmlResponse()

    monkeypatch.setattr(telephony.aiohttp, "ClientSession", HtmlSession)
    before = {s.id for s in sessions.all()}
    with caplog.at_level("WARNING"):
        r = client.post("/api/call", json={"to": "+15550001"}, headers=H)
    assert r.status_code == 502
    assert "secret-proxy-detail" not in r.text
    assert f"HTTP {status}" in caplog.text
    created = [s for s in sessions.all() if s.id not in before]
    assert len(created) == 1
    assert created[0].status == "ended"
    assert created[0].end_reason == "dial_failed"


LOUD, QUIET = b"\x00\x20" * 160, b"\x05\x00" * 160


def test_is_silent():
    assert is_silent(b"") and is_silent(QUIET) and not is_silent(LOUD)


class _SilenceCall:
    """Transport + WebSocket: sends `chunk` every 20 ms until stopped."""

    def __init__(self, chunk):
        self.chunk, self.code = chunk, None

    async def stream_audio_from_pion(self, session_id):
        while True:
            yield self.chunk
            await asyncio.sleep(0.02)

    async def stream_audio_to_pion(self, session_id, pcm_stream, sample_rate):
        async for _ in pcm_stream:
            pass

    async def close(self, code=1000, reason=""):
        self.code = code


@pytest.mark.parametrize("chunk,timeout,hangs_up", [(QUIET, 0.2, True), (LOUD, 0.2, False), (QUIET, 0, False)])
def test_silence_timeout(monkeypatch, chunk, timeout, hangs_up):
    monkeypatch.setattr(settings, "SILENCE_TIMEOUT_SECONDS", timeout)

    async def run():
        call = _SilenceCall(chunk)
        p = AudioPipeline(Session("s1", 0), call, call, ai=EchoClient())
        task = asyncio.create_task(p.run())
        await asyncio.sleep(0.6)
        await p.stop()
        await task
        return call.code, p.silence_timed_out

    assert asyncio.run(run()) == ((4409, True) if hangs_up else (None, False))


def test_ai_audio_counts_until_it_has_played(monkeypatch):
    monkeypatch.setattr(settings, "SILENCE_TIMEOUT_SECONDS", 10)

    async def run():
        p = AudioPipeline(Session("s1", 0), object(), None, ai=EchoClient())
        now = asyncio.get_running_loop().time()
        for _ in range(100):  # 1 s of 16 kHz audio, produced all at once
            p._heard_ai(LOUD)
        queued = p._last_sound - now
        await p._interrupted()
        return queued, p._last_sound - now

    queued, after_interrupt = asyncio.run(run())
    assert 0.9 < queued < 1.2 and after_interrupt < 0.2


def test_phone_call_ends_with_reason_silence(client, monkeypatch):
    monkeypatch.setattr(settings, "SILENCE_TIMEOUT_SECONDS", 0.2)
    s = sessions.create(provider="echo", channel="phone")
    with client.websocket_connect(f"/twilio/stream/{s.id}") as ws:
        token = make_token(s.id, s.expires_at)
        ws.send_json({"event": "start", "start": {"streamSid": "MZ1", "customParameters": {"token": token}}})
        assert ws.receive()["code"] == 4409
    assert s.end_reason == "silence"
