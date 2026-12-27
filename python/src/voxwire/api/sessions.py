import asyncio
import re
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, SecretStr

from voxwire.core.auth import apply_scope, rate_limit, require_api_key
from voxwire.core.config import settings
from voxwire.core import store
from voxwire.core.ice_config import get_ice_config
from voxwire.core.session_manager import make_token, sessions
from voxwire.services.providers import resolve_provider
from voxwire.services.recorder import recording_path

router = APIRouter(dependencies=[Depends(require_api_key)])


class Tool(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    description: str = ""
    parameters: dict = Field(default_factory=lambda: {"type": "object", "properties": {}})


class SessionCreate(BaseModel):
    system_prompt: Optional[str] = Field(default=None, max_length=20_000)
    provider: Optional[Literal["gemini", "openai", "echo"]] = None
    voice: Optional[str] = None
    model: Optional[str] = None
    ttl_seconds: Optional[int] = Field(default=None, ge=10, le=86_400)
    metadata: dict = Field(default_factory=dict)
    tools: list[Tool] = Field(default_factory=list, max_length=64)
    tool_webhook_url: Optional[str] = None
    webhook_url: Optional[str] = None
    record: bool = False
    language: Optional[str] = Field(default=None, pattern=r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8})*$")
    max_seconds: Optional[int] = Field(default=None, ge=10)  # capped by MAX_CALL_SECONDS
    tool_timeout_seconds: float = Field(default=10, gt=0, le=120)
    # The caller's own key for `provider` (gemini or openai), used for this call only: kept in memory while the
    # call lasts, never saved, logged or returned. Lets each of your users bring their own AI key.
    provider_api_key: Optional[SecretStr] = Field(default=None, min_length=8, max_length=512)


def _metadata_filter(request: Request) -> dict:
    """?metadata.organizationId=o1 -> {"organizationId": "o1"}."""
    out = {}
    for k, v in request.query_params.items():
        if k.startswith("metadata."):
            name = k[len("metadata."):]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise HTTPException(422, f"bad metadata key {name!r}")
            out[name] = v
    return out


def _matches(metadata: dict, flt: dict) -> bool:
    return all(str(metadata.get(k)) == v for k, v in flt.items())


def new_session(req: SessionCreate, key: str, channel: str = "webrtc"):
    """Shared by the REST API and phone calls: checks limits, then creates the session."""
    rate_limit(key)
    if sessions.active_count() >= settings.MAX_CONCURRENT_CALLS:
        raise HTTPException(429, "server is at its concurrent call limit")
    if req.provider_api_key and req.provider not in ("gemini", "openai"):
        raise HTTPException(422, 'provider_api_key needs provider "gemini" or "openai"')
    if req.provider and not req.provider_api_key and resolve_provider(req.provider) != req.provider:
        raise HTTPException(422, f"provider {req.provider!r} is not configured on this server")
    if req.tools and not req.tool_webhook_url:
        raise HTTPException(422, "tools need a tool_webhook_url")
    if req.record and not settings.RECORDINGS_DIR:
        raise HTTPException(422, "recording is disabled on this server (set RECORDINGS_DIR)")
    req.metadata = apply_scope(key, req.metadata)
    fields = req.model_dump(exclude={"ttl_seconds"})
    fields["tools"] = [t.model_dump() for t in req.tools]
    fields["webhook_url"] = req.webhook_url or settings.WEBHOOK_URL or None
    fields["provider"] = req.provider if req.provider_api_key else resolve_provider(req.provider)
    fields["provider_api_key"] = req.provider_api_key.get_secret_value() if req.provider_api_key else None
    return sessions.create(ttl_seconds=req.ttl_seconds, api_key=key, channel=channel, **fields)


@router.post("/session")
async def create_session(req: SessionCreate, key: str = Depends(require_api_key)):
    s = new_session(req, key)
    return {**s.public(), "token": make_token(s.id, s.expires_at), "ice_servers": get_ice_config()["iceServers"]}


def _live(session_id: str, key: str):
    """A session this key owns that is still in memory, or None. Keys never see each other's calls."""
    s = sessions.get(session_id)
    return s if s and (key == "dev" or s.api_key == key) else None


def _any(session_id: str, key: str) -> dict:
    """Live session, else the call log. 404 if neither."""
    s = _live(session_id, key)
    if s:
        return {**s.public(), "transcript": s.transcript}
    row = store.get(session_id, key)
    if not row:
        raise HTTPException(404, "session not found")
    return row


@router.get("/sessions")
async def list_sessions(request: Request, limit: int = Query(default=50, ge=1), key: str = Depends(require_api_key)):
    """Recent ended calls (from the call log) plus calls still in progress. Filter with ?metadata.<key>=<value>."""
    flt = _metadata_filter(request)
    sessions.sweep()  # an unused session past its ttl is gone (404), so it must not be listed
    live = [s.public() for s in sessions.all() if (key == "dev" or s.api_key == key) and _matches(s.metadata, flt)]
    return {"active": [s for s in live if s["status"] != "ended"], "recent": store.recent(key, min(limit, 500), flt)}


@router.get("/usage")
async def get_usage(request: Request, days: int = Query(default=30, ge=1), key: str = Depends(require_api_key)):
    flt = _metadata_filter(request)
    active = sum(1 for s in sessions.all() if s.status == "active" and (key == "dev" or s.api_key == key)
                 and _matches(s.metadata, flt))
    return {**store.usage(key, min(days, 365), flt), "active_calls": active}


@router.get("/session/{session_id}")
async def get_session(session_id: str, key: str = Depends(require_api_key)):
    data = _any(session_id, key)
    data.pop("transcript", None)
    return data


@router.get("/session/{session_id}/transcript")
async def get_transcript(session_id: str, key: str = Depends(require_api_key)):
    data = _any(session_id, key)
    return {"session_id": session_id, "status": data["status"], "transcript": data["transcript"]}


@router.get("/session/{session_id}/recording/{side}")
async def get_recording(session_id: str, side: Literal["user", "ai"], key: str = Depends(require_api_key)):
    _any(session_id, key)  # ownership check
    path = recording_path(session_id, side)
    if not path or not path.exists():
        raise HTTPException(404, "no recording")
    return FileResponse(path, media_type="audio/wav")


class SessionUpdate(BaseModel):
    context: Optional[str] = Field(default=None, max_length=20_000)  # told to the AI mid-call
    metadata: Optional[dict] = None  # merged into the session's metadata


@router.patch("/session/{session_id}")
async def update_session(session_id: str, req: SessionUpdate, key: str = Depends(require_api_key)):
    s = _live(session_id, key)
    if not s or s.status == "ended":
        raise HTTPException(404, "session not found or already ended")
    if req.context:
        if s.status != "active" or not s.pipeline:
            raise HTTPException(409, "context can only be added during the call")
        try:
            await s.pipeline.ai.add_context(req.context)
        except Exception as e:
            raise HTTPException(502, f"the AI provider refused the update: {e}")
    if req.metadata:
        s.metadata = apply_scope(key, {**s.metadata, **req.metadata})
    return s.public()


@router.delete("/session/{session_id}")
async def delete_session(session_id: str, key: str = Depends(require_api_key)):
    s = _live(session_id, key)
    if not s:
        raise HTTPException(404, "session not found")
    if s.ws is not None:
        # Don't await the close handshake: an unresponsive client would hang this request.
        # signaling's finally block does the cleanup once the socket drops.
        asyncio.create_task(s.ws.close(code=4000, reason="ended by API"))
    sessions.finish(s, reason="api")
    return {"ok": True}
