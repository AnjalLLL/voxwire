"""Small client for a running Voxwire server (self-hosted or managed).

Standard library only, so `from voxwire import VoxwireClient` works in any app
without pulling the server's dependencies into the request path.
"""
import hashlib
import hmac
import http.client
import json
import urllib.error
import urllib.request
from urllib.parse import quote
from typing import Optional


class VoxwireError(Exception):
    """Raised when the server returns an error or cannot be reached.

    `status` is the HTTP status (None when the server could not be reached); `retryable` is True for
    network errors, 429 and 5xx, where trying again later can work.
    """

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status
        self.retryable = status is None or status == 429 or status >= 500


def verify_signature(body: bytes, header: str, secret: str) -> bool:
    """Check an `X-Voxwire-Signature` header against the raw request body and shared secret.

    Returns False for a missing, empty or non-ASCII header instead of raising.
    """
    if not isinstance(header, str) or not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    try:
        return hmac.compare_digest(expected.encode("ascii"), header.encode("ascii"))
    except (UnicodeEncodeError, TypeError):
        return False


def _meta_query(metadata: Optional[dict]) -> str:
    return "".join(f"&{quote(f'metadata.{k}')}={quote(str(v))}" for k, v in (metadata or {}).items())


class VoxwireClient:
    def __init__(self, base_url: str = "http://localhost:8000", api_key: Optional[str] = None, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, body: Optional[dict] = None, raw: bool = False):
        """The parsed JSON answer, or with `raw=True` the answer's bytes (a recording)."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                content = resp.read()
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode(errors="replace")
            except (TimeoutError, http.client.IncompleteRead, http.client.BadStatusLine, OSError):
                detail = ""
            finally:
                e.close()
            raise VoxwireError(f"{method} {path} failed: {e.code} {detail}".rstrip(), e.code) from e
        except urllib.error.URLError as e:
            raise VoxwireError(f"cannot reach {self.base_url}: {e.reason}") from e
        except TimeoutError as e:
            raise VoxwireError(f"{method} {path} timed out after {self.timeout}s") from e
        except (http.client.IncompleteRead, http.client.BadStatusLine, OSError) as e:
            raise VoxwireError(
                f"{method} {path} failed: incomplete response ({type(e).__name__})"
            ) from e
        if raw:
            return content
        try:
            return json.loads(content or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise VoxwireError(f"{method} {path} returned a non-JSON response (HTTP {status})", status) from e

    def health(self) -> dict:
        return self._request("GET", "/api/health")

    def create_session(self, system_prompt: Optional[str] = None, **options) -> dict:
        """Create a call. options: voice, model, language, ttl_seconds, max_seconds,
        metadata, tools, tool_webhook_url, tool_timeout_seconds, webhook_url, record, and provider_api_key
        (your user's own Gemini or OpenAI key for this call; needs provider).

        Returns the session plus `token` and `signaling_url`; give signaling_url to the browser.
        """
        session = self._request("POST", "/api/session", {"system_prompt": system_prompt, **options})
        session["signaling_url"] = self.signaling_url(session["session_id"], session.get("token"))
        return session

    def call(self, to: str, system_prompt: Optional[str] = None, **options) -> dict:
        """Have the AI phone a number (`to` in E.164 format, such as "+15551234567"). Takes the same options as
        create_session. The server needs Twilio set up (see docs/phone.md). Returns the session; it has no
        `signaling_url`, because no browser joins a phone call."""
        return self._request("POST", "/api/call", {"to": to, "system_prompt": system_prompt, **options})

    def get_session(self, session_id: str) -> dict:
        return self._request("GET", f"/api/session/{session_id}")

    def get_transcript(self, session_id: str) -> dict:
        """The conversation so far, or the final one after the call: {session_id, status, transcript}."""
        return self._request("GET", f"/api/session/{session_id}/transcript")

    def get_recording(self, session_id: str, side: str) -> bytes:
        """The call's recording as a WAV file's bytes. `side` is "user" (the caller) or "ai"; the call must
        have been created with record=True. A call without that recording raises VoxwireError (404)."""
        if side not in ("user", "ai"):
            raise ValueError('side must be "user" or "ai"')
        return self._request("GET", f"/api/session/{quote(session_id)}/recording/{side}", raw=True)

    def end_session(self, session_id: str) -> dict:
        return self._request("DELETE", f"/api/session/{session_id}")

    def list_sessions(self, limit: int = 50, metadata: Optional[dict] = None) -> dict:
        """Calls in progress (`active`) and the latest finished ones (`recent`), optionally only those whose
        metadata has these values."""
        return self._request("GET", f"/api/sessions?limit={int(limit)}{_meta_query(metadata)}")

    def usage(self, days: int = 30, metadata: Optional[dict] = None) -> dict:
        """Call and minute totals for the last `days` days, with a per-day breakdown. `metadata` filters, e.g.
        {"organizationId": "o1"}."""
        return self._request("GET", f"/api/usage?days={int(days)}{_meta_query(metadata)}")

    def update_session(self, session_id: str, context: Optional[str] = None, metadata: Optional[dict] = None) -> dict:
        """Tell the AI something mid-call (`context`), or merge `metadata` into the session."""
        return self._request("PATCH", f"/api/session/{session_id}", {"context": context, "metadata": metadata})

    # ---- rooms ----

    def create_room(self, name: Optional[str] = None, **options) -> dict:
        """A room people join to talk to each other. options: key (find-or-create: returns your active room with
        this key if there is one; see "created"), max_participants, metadata, webhook_url, empty_timeout_seconds."""
        return self._request("POST", "/api/room", {"name": name, **options})

    def get_room(self, room_id: str) -> dict:
        return self._request("GET", f"/api/room/{room_id}")

    def list_rooms(self, metadata: Optional[dict] = None) -> list[dict]:
        return self._request("GET", f"/api/rooms?{_meta_query(metadata).lstrip('&')}")["rooms"]

    def end_room(self, room_id: str) -> dict:
        return self._request("DELETE", f"/api/room/{room_id}")

    def room_token(self, room_id: str, identity: str, **options) -> dict:
        """A pass for one person. options: name, can_publish, can_subscribe, is_moderator, ttl_seconds, metadata.

        Returns `token` and `signaling_url`; give both to the browser's joinRoom().
        """
        res = self._request("POST", f"/api/room/{room_id}/token", {"identity": identity, **options})
        scheme, _, host = self.base_url.partition("://")
        res["signaling_url"] = ("wss://" if scheme == "https" else "ws://") + host + res["signaling_path"]
        return res

    def mute_participant(self, room_id: str, identity: str, muted: bool = True) -> dict:
        return self._request("POST", f"/api/room/{room_id}/participants/{quote(identity)}/mute", {"muted": muted})

    def remove_participant(self, room_id: str, identity: str) -> dict:
        return self._request("POST", f"/api/room/{room_id}/participants/{quote(identity)}/remove", {})

    def revoke_identity(self, identity: str) -> dict:
        """Every pass issued so far for this identity stops working, in all your rooms; it is disconnected."""
        return self._request("POST", f"/api/identities/{quote(identity)}/revoke", {})

    def add_agent(self, room_id: str, system_prompt: Optional[str] = None, **options) -> dict:
        """Put an AI in the room. options: identity, name, listen ("push_to_talk" or "always"), and the
        create_session options (provider, voice, language, tools, tool_webhook_url, ...)."""
        return self._request("POST", f"/api/room/{room_id}/agent", {"system_prompt": system_prompt, **options})

    def remove_agent(self, room_id: str) -> dict:
        return self._request("DELETE", f"/api/room/{room_id}/agent")

    def signaling_url(self, session_id: str, token: Optional[str] = None) -> str:
        scheme, _, host = self.base_url.partition("://")
        ws = ("wss://" if scheme == "https" else "ws://") + host
        url = f"{ws}/ws/signaling/{session_id}"
        return f"{url}?token={token}" if token else url
