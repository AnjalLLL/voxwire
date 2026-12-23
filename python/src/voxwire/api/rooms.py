"""Rooms: REST API, room passes, moderation, the AI agent, and the room signaling WebSocket.

The browser talks to /ws/room/{id}; this relays its WebRTC signaling to the SFU over one gRPC
stream per participant and handles the room-level messages (mute, moderation, push-to-talk) itself.
"""
import asyncio
import json
import logging
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from voxwire.api.sessions import SessionCreate, _matches, _metadata_filter, new_session
from voxwire.core.auth import apply_scope, rate_limit, require_api_key
from voxwire.core.config import settings
from voxwire.core.ice_config import get_ice_config
from voxwire.core.rooms import ROOM_PROTOCOL, Participant, Room, make_room_token, new_jti, rooms, verify_room_token
from voxwire.core.session_manager import sessions
from voxwire.proto import sfu_pb2
from voxwire.services.audio_pipeline import AudioPipeline
from voxwire.services.pion_client import PionClient, pick_sfu

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_api_key)])
ws_router = APIRouter()

IDENTITY = r"^[A-Za-z0-9_.:@-]{1,128}$"


class RoomCreate(BaseModel):
    key: Optional[str] = Field(default=None, min_length=1, max_length=200,
                               description="Find-or-create: returns this API key's active room with this key if any")
    name: Optional[str] = Field(default=None, max_length=200)
    max_participants: int = Field(default=50, ge=1, le=1000)
    metadata: dict = Field(default_factory=dict)
    webhook_url: Optional[str] = None
    empty_timeout_seconds: Optional[int] = Field(default=None, ge=10, le=86_400)


class TokenCreate(BaseModel):
    identity: str = Field(pattern=IDENTITY)
    name: str = Field(default="", max_length=200)
    can_publish: bool = True
    can_subscribe: bool = True
    is_moderator: bool = False
    ttl_seconds: int = Field(default=3600, ge=10, le=86_400)
    metadata: dict = Field(default_factory=dict)


class MuteBody(BaseModel):
    muted: bool = True


class AgentCreate(SessionCreate):
    identity: str = Field(default="agent", pattern=IDENTITY)
    name: str = Field(default="AI", max_length=200)
    listen: Literal["push_to_talk", "always"] = "push_to_talk"


def _room(room_id: str, key: str, active: bool = False) -> Room:
    r = rooms.get(room_id)
    if not r or (key != "dev" and r.api_key != key):
        raise HTTPException(404, "room not found")
    if active and r.status != "active":
        raise HTTPException(409, "room has ended")
    return r


@router.post("/room")
async def create_room(req: RoomCreate, key: str = Depends(require_api_key)):
    rate_limit(key)
    fields = dict(name=req.name, max_participants=req.max_participants, metadata=apply_scope(key, req.metadata),
                  webhook_url=req.webhook_url or settings.WEBHOOK_URL or None, sfu_url=pick_sfu(),
                  empty_timeout_seconds=req.empty_timeout_seconds or settings.ROOM_EMPTY_TIMEOUT_SECONDS)
    if not req.key:
        return {**rooms.create(api_key=key, **fields).public(), "created": True}
    try:
        r, created = rooms.find_or_create(key, req.key, **fields)
    except LookupError:
        raise HTTPException(409, "another server process holds an active room with this key")
    return {**r.public(), "created": created}


@router.get("/rooms")
async def list_rooms(request: Request, key: str = Depends(require_api_key)):
    """Active rooms. Filter with ?metadata.<key>=<value>."""
    flt = _metadata_filter(request)
    return {"rooms": [r.public() for r in rooms.all() if r.status == "active" and (key == "dev" or r.api_key == key)
                      and _matches(r.metadata, flt)]}


@router.get("/room/{room_id}")
async def get_room(room_id: str, key: str = Depends(require_api_key)):
    return _room(room_id, key).public()


@router.delete("/room/{room_id}")
async def delete_room(room_id: str, key: str = Depends(require_api_key)):
    await rooms.end(_room(room_id, key, active=True), "api")
    return {"ok": True}


@router.post("/room/{room_id}/token")
async def room_token(room_id: str, req: TokenCreate, key: str = Depends(require_api_key)):
    """A pass for one person. Hand the token to their browser; it is not single-use until it expires."""
    r = _room(room_id, key, active=True)
    now = time.time()
    exp = int(now) + req.ttl_seconds
    token = make_room_token({"room": r.id, "identity": req.identity, "name": req.name or req.identity,
                             "pub": req.can_publish, "sub": req.can_subscribe, "mod": req.is_moderator,
                             "md": req.metadata, "iat": now, "exp": exp, "jti": new_jti()})
    return {"room_id": r.id, "identity": req.identity, "token": token, "expires_at": exp,
            "signaling_path": f"/ws/room/{r.id}", "ice_servers": get_ice_config(req.ttl_seconds)["iceServers"]}


async def set_muted(r: Room, identity: str, muted: bool) -> None:
    """Moderator mute: the SFU drops the participant's audio until a moderator unmutes them."""
    p = r.participants.get(identity)
    if not p:
        raise HTTPException(404, "participant not in room")
    (r.moderator_muted.add if muted else r.moderator_muted.discard)(identity)
    try:
        await PionClient(r.sfu_url).room_control("server_mute", room=r.id, identity=identity, muted=muted)
    except Exception as e:
        logger.error(f"[room {r.id}] server mute failed: {e}")
        raise HTTPException(502, "media server unavailable")
    r.save()
    r.send({"type": "muted" if muted else "unmuted", "identity": identity, "by": "moderator"})


async def remove(r: Room, identity: str, reason: str = "removed by a moderator") -> None:
    """Disconnect a participant. Their pass stops working for this room; a new pass works."""
    p = r.participants.get(identity)
    if not p:
        raise HTTPException(404, "participant not in room")
    r.removed.add(p.jti)
    r.save()
    try:
        await p.ws.send_json({"type": "removed"})
        await p.ws.close(code=4403, reason=reason)
    except Exception:
        pass


@router.post("/room/{room_id}/participants/{identity}/mute")
async def mute_participant(room_id: str, identity: str, body: MuteBody = MuteBody(),
                           key: str = Depends(require_api_key)):
    await set_muted(_room(room_id, key, active=True), identity, body.muted)
    return {"ok": True}


@router.post("/room/{room_id}/participants/{identity}/remove")
async def remove_participant(room_id: str, identity: str, key: str = Depends(require_api_key)):
    await remove(_room(room_id, key, active=True), identity)
    return {"ok": True}


@router.post("/identities/{identity}/revoke")
async def revoke_identity(identity: str = Path(pattern=IDENTITY), key: str = Depends(require_api_key)):
    """Every pass issued so far for this identity, in any of this API key's rooms, stops working, and the
    identity is disconnected from those rooms. Passes issued afterwards work."""
    at = rooms.revoke(key, identity)
    out = []
    for r in rooms.all():
        if r.status == "active" and r.api_key == key and identity in r.participants:
            await remove(r, identity, "access revoked")
            out.append(r.id)
    return {"identity": identity, "revoked_at": at, "disconnected_from": out}


# ---- the AI agent ----

class AgentSocket:
    """What AudioPipeline and the session see as the agent's "WebSocket": captions go to the whole
    room, and closing it (failure, silence, DELETE) stops the agent."""

    def __init__(self, room: Room):
        self.room = room
        self.close_code: Optional[int] = None

    async def send_json(self, msg: dict) -> None:
        self.room.send(msg)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_code = code
        task = self.room.agent_task
        if task and task is not asyncio.current_task():  # from inside, run() is already returning
            task.cancel()


@router.post("/room/{room_id}/agent")
async def add_agent(room_id: str, req: AgentCreate, key: str = Depends(require_api_key)):
    r = _room(room_id, key, active=True)
    if r.agent:
        raise HTTPException(409, "the room already has an agent")
    if req.identity in r.participants:
        raise HTTPException(409, f"{req.identity!r} is already a participant")
    fields = req.model_dump(exclude={"identity", "name", "listen"})
    fields["metadata"] = {**r.metadata, **req.metadata, "room_id": r.id}
    s = new_session(SessionCreate(**fields), key, channel="room")
    s.room_id, s.agent_identity, s.sfu_url = r.id, req.identity, r.sfu_url
    pion = PionClient(r.sfu_url)
    try:
        await pion.room_control("add_agent", room=r.id, session_id=s.id, identity=req.identity,
                                listen_all=req.listen == "always")
    except Exception as e:
        await pion.close()
        sessions.finish(s, "sfu_unavailable")
        raise HTTPException(502, f"media server unavailable: {e}")
    r.agent = Participant(identity=req.identity, name=req.name, metadata={}, can_publish=True, can_subscribe=True,
                          is_moderator=False, jti="", is_agent=True)
    r.agent_session, r.agent_listen = s, req.listen
    sock = AgentSocket(r)
    sessions.start(s, sock)
    r.agent_task = asyncio.create_task(_run_agent(r, s, pion, sock))
    rooms.joined(r, r.agent)
    return {**s.public(), "identity": req.identity, "listen": req.listen}


async def _run_agent(r: Room, s, pion: PionClient, sock: AgentSocket) -> None:
    pipeline = s.pipeline = AudioPipeline(s, pion, sock)
    reason = "hangup"
    limit = min(s.max_seconds or settings.MAX_CALL_SECONDS, settings.MAX_CALL_SECONDS)
    try:
        await asyncio.wait_for(pipeline.run(), timeout=limit)
        if asyncio.current_task().cancelling():  # run() swallows the cancel from DELETE agent / room
            reason = "api"
    except asyncio.TimeoutError:
        reason = "max_duration"
    except asyncio.CancelledError:
        reason = "api"
    finally:
        if pipeline.failed or sock.close_code == 1011:
            sessions.ai_errors_total += 1
            reason = "ai_error"
        elif pipeline.silence_timed_out:
            reason = "silence"
        # bookkeeping first, without awaiting: a cancellation during cleanup can't leave the session active
        s.pipeline = None
        sessions.finish(s, reason)
        agent, r.agent, r.agent_session, r.agent_task = r.agent, None, None, None
        if agent:
            rooms.left(r, agent)
        await pipeline.stop()
        await pion.end_session(s.id)
        await pion.close()


@router.delete("/room/{room_id}/agent")
async def remove_agent(room_id: str, key: str = Depends(require_api_key)):
    r = _room(room_id, key)
    if not r.agent_task:
        raise HTTPException(404, "the room has no agent")
    task = r.agent_task
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return {"ok": True}


async def _agent_listen(r: Room, identity: str, active: bool) -> None:
    if not r.agent_session:
        return
    if active:
        r.agent_session.speaker = identity
    try:
        await PionClient(r.sfu_url).room_control("agent_listen", room=r.id, identity=identity, active=active)
    except Exception as e:
        logger.error(f"[room {r.id}] agent_listen failed: {e}")


# ---- signaling ----

RELAYED = {"offer", "answer", "ice-candidate", "set_quality"}


@ws_router.websocket("/ws/room/{room_id}")
async def room_signaling(ws: WebSocket, room_id: str):
    """First message: {"type": "join", "token": ..., "protocol": 1}. See docs/protocol.md."""
    await ws.accept()
    r = rooms.get(room_id)
    if not r or r.status != "active":
        await ws.close(code=4404, reason="unknown or ended room")
        return
    try:
        first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
    except Exception:
        await ws.close(code=4401, reason="expected a join message")
        return
    if first.get("type") != "join":
        await ws.close(code=4401, reason="expected a join message")
        return
    if first.get("protocol") != ROOM_PROTOCOL:
        await ws.close(code=4400, reason=f"unsupported protocol version; this server speaks {ROOM_PROTOCOL}")
        return
    claims = verify_room_token(room_id, first.get("token"))
    if not claims:
        await ws.close(code=4401, reason="invalid or expired token")
        return
    if claims["jti"] in r.removed or rooms.is_revoked(r, claims):
        await ws.close(code=4403, reason="removed from this room")
        return
    identity = claims["identity"]
    old = r.participants.get(identity)
    if not old and len(r.participants) >= r.max_participants:
        await ws.close(code=4430, reason="room is full")
        return
    if not old and rooms.participant_count() >= settings.MAX_ROOM_PARTICIPANTS:
        await ws.close(code=4431, reason="server participant limit reached")
        return
    if old:  # one identity, one connection: the newest wins
        try:
            await old.ws.close(code=4001, reason="joined from another connection")
        except Exception:
            pass

    p = Participant(identity=identity, name=claims["name"], metadata=claims.get("md") or {},
                    can_publish=claims["pub"], can_subscribe=claims["sub"], is_moderator=claims["mod"],
                    jti=claims["jti"], ws=ws)
    r.participants[identity] = p
    pion = PionClient(r.sfu_url)
    call = pion.room_signal()
    try:
        await call.write(sfu_pb2.Json(json=json.dumps({
            "type": "join", "room": r.id, "identity": identity, "can_publish": p.can_publish,
            "can_subscribe": p.can_subscribe, "muted": identity in r.moderator_muted})))
    except Exception as e:
        logger.error(f"[room {r.id}] SFU unavailable: {e}")
        call.cancel()
        await pion.close()
        if r.participants.get(identity) is p:
            del r.participants[identity]
        await ws.close(code=1011, reason="media server unavailable")
        return

    others = [o.public(r) for o in r.participants.values() if o is not p]
    if r.agent:
        others.append(r.agent.public(r))
    await ws.send_json({"type": "joined", "protocol": ROOM_PROTOCOL, "room_id": r.id, "room_name": r.name,
                        "room_metadata": r.metadata, "participant": p.public(r), "participants": others,
                        "agent_listen": r.agent_listen if r.agent else None})
    rooms.joined(r, p)
    logger.info(f"[room {r.id}] {identity} joined")

    async def from_browser():
        while True:
            msg = json.loads(await ws.receive_text())
            t = msg.get("type")
            if t in RELAYED:
                await call.write(sfu_pb2.Json(json=json.dumps(msg)))
            elif t == "mute":
                p.muted = bool(msg.get("muted"))
                r.send({"type": "muted" if p.muted else "unmuted", "identity": identity, "by": identity})
            elif t == "agent_talk":  # push-to-talk to the room's AI
                await _agent_listen(r, identity, bool(msg.get("active")))
            elif t in ("mute_participant", "remove_participant"):
                if not p.is_moderator:
                    await ws.send_json({"type": "error", "message": "only moderators can do that"})
                    continue
                try:
                    if t == "mute_participant":
                        await set_muted(r, msg.get("identity", ""), bool(msg.get("muted", True)))
                    else:
                        await remove(r, msg.get("identity", ""))
                except HTTPException as e:
                    await ws.send_json({"type": "error", "message": e.detail})

    async def from_sfu():
        async for m in call:
            if '"media_state"' in m.json:  # for GET /api/room, not the browser (it names IP addresses)
                st = json.loads(m.json)
                p.media.setdefault(st.pop("target", "?"), {}).update({k: v for k, v in st.items() if k != "type"})
                continue
            if r.agent_session and r.agent_listen == "always" and '"active_speakers"' in m.json:
                speakers = json.loads(m.json).get("identities") or []
                if speakers and speakers[0] != r.agent_session.agent_identity:
                    r.agent_session.speaker = speakers[0]
            await ws.send_text(m.json)

    tasks = [asyncio.create_task(from_browser()), asyncio.create_task(from_sfu())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t.exception() and not isinstance(t.exception(), (WebSocketDisconnect, RuntimeError)):
                logger.error(f"[room {r.id}] {identity}: {t.exception()!r}")
    finally:
        for t in tasks:
            t.cancel()
        call.cancel()
        await pion.close()
        if r.agent_session and r.agent_session.speaker == identity:
            await _agent_listen(r, identity, False)
        if r.participants.get(identity) is p:
            del r.participants[identity]
            rooms.left(r, p)
        logger.info(f"[room {r.id}] {identity} left")
        try:
            await ws.close()
        except Exception:
            pass
