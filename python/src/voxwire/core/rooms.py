"""Rooms: long-lived spaces where people talk to each other (and optionally to an AI agent).

The SFU forwards the media; this module holds who is in which room, signs room passes,
and sends room events. shortcut: in-memory, one API server process (like sessions).
"""
import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from voxwire.core.config import SECRET
from voxwire.services import webhooks
from voxwire.services.pion_client import sfu_load

ROOM_PROTOCOL = 1  # bump when the room signaling messages change incompatibly


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_room_token(claims: dict) -> str:
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(SECRET, f"room.{body}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_room_token(room_id: str, token: Optional[str]) -> Optional[dict]:
    """The pass's claims if it is genuine, unexpired and for this room."""
    if not token or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    good = hmac.new(SECRET, f"room.{body}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        return None
    if claims.get("room") != room_id or claims.get("exp", 0) < time.time():
        return None
    return claims


@dataclass
class Participant:
    identity: str
    name: str
    metadata: dict
    can_publish: bool
    can_subscribe: bool
    is_moderator: bool
    jti: str
    ws: Any = None
    joined_at: float = field(default_factory=time.time)
    muted: bool = False
    is_agent: bool = False

    def public(self, room: "Room") -> dict:
        return {"identity": self.identity, "name": self.name, "metadata": self.metadata,
                "muted": self.muted or self.identity in room.moderator_muted,
                "muted_by_moderator": self.identity in room.moderator_muted,
                "can_publish": self.can_publish, "is_moderator": self.is_moderator,
                "is_agent": self.is_agent, "joined_at": self.joined_at}


@dataclass
class Room:
    id: str
    name: Optional[str]
    max_participants: int
    metadata: dict
    webhook_url: Optional[str]
    empty_timeout_seconds: int
    api_key: str
    sfu_url: str
    created_at: float = field(default_factory=time.time)
    status: str = "active"  # active -> ended
    ended_at: Optional[float] = None
    end_reason: Optional[str] = None
    participants: dict[str, Participant] = field(default_factory=dict)
    removed: set = field(default_factory=set)  # jti of passes a moderator revoked
    moderator_muted: set = field(default_factory=set)  # identities; survives rejoining
    agent: Optional[Participant] = None
    agent_session: Any = None
    agent_task: Optional[asyncio.Task] = None
    agent_listen: str = "push_to_talk"
    _empty_timer: Optional[asyncio.TimerHandle] = None

    def public(self) -> dict:
        people = [p.public(self) for p in self.participants.values()]
        if self.agent:
            people.append(self.agent.public(self))
        return {"room_id": self.id, "name": self.name, "status": self.status, "metadata": self.metadata,
                "max_participants": self.max_participants, "empty_timeout_seconds": self.empty_timeout_seconds,
                "created_at": self.created_at, "ended_at": self.ended_at, "end_reason": self.end_reason,
                "num_participants": len(self.participants), "participants": people,
                "agent_session_id": self.agent_session.id if self.agent_session else None}

    def send(self, msg: dict, exclude: Optional[str] = None) -> None:
        """Best-effort message to every browser in the room."""
        for p in list(self.participants.values()):
            if p.identity != exclude and p.ws is not None:
                asyncio.get_running_loop().create_task(_send(p.ws, msg))

    def event(self, name: str, data: dict) -> None:
        webhooks.send_event(self.webhook_url, name, {"room_id": self.id, "room_metadata": self.metadata, **data})


async def _send(ws, msg: dict) -> None:
    try:
        await ws.send_json(msg)
    except Exception:
        pass  # that participant is leaving


class RoomManager:
    def __init__(self):
        self._rooms: dict[str, Room] = {}

    def create(self, **fields) -> Room:
        self.sweep()
        r = Room(id=str(uuid.uuid4()), **fields)
        self._rooms[r.id] = r
        sfu_load[r.sfu_url] = sfu_load.get(r.sfu_url, 0) + 1
        r.event("room.started", r.public())
        self.schedule_empty_check(r)
        return r

    def get(self, room_id: str) -> Optional[Room]:
        return self._rooms.get(room_id)

    def all(self) -> list[Room]:
        return list(self._rooms.values())

    def participant_count(self) -> int:
        return sum(len(r.participants) for r in self._rooms.values() if r.status == "active")

    def schedule_empty_check(self, r: Room) -> None:
        if r._empty_timer:
            r._empty_timer.cancel()
        r._empty_timer = asyncio.get_running_loop().call_later(
            r.empty_timeout_seconds, lambda: r.status == "active" and not r.participants and
            asyncio.get_running_loop().create_task(self.end(r, "empty")))

    def joined(self, r: Room, p: Participant) -> None:
        if r._empty_timer:
            r._empty_timer.cancel()
            r._empty_timer = None
        r.send({"type": "participant_joined", "participant": p.public(r)}, exclude=p.identity)
        r.event("participant.joined", {"participant": p.public(r)})

    def left(self, r: Room, p: Participant) -> None:
        r.send({"type": "participant_left", "identity": p.identity})
        r.event("participant.left", {"participant": p.public(r),
                                     "duration_seconds": round(time.time() - p.joined_at, 1)})
        if not r.participants and r.status == "active":
            self.schedule_empty_check(r)

    async def end(self, r: Room, reason: str = "api") -> None:
        if r.status == "ended":
            return
        r.status, r.ended_at, r.end_reason = "ended", time.time(), reason
        sfu_load[r.sfu_url] -= 1
        if r._empty_timer:
            r._empty_timer.cancel()
        if r.agent_task:
            r.agent_task.cancel()
        for p in list(r.participants.values()):
            await _send(p.ws, {"type": "room_ended", "reason": reason})
            try:
                await p.ws.close(code=4000, reason="room ended")
            except Exception:
                pass
        r.event("room.ended", {**r.public(), "reason": reason})

    def sweep(self) -> None:
        now = time.time()
        for rid, r in list(self._rooms.items()):
            if r.status == "ended" and now - r.ended_at > 3600:
                del self._rooms[rid]


def new_jti() -> str:
    return secrets.token_hex(8)


rooms = RoomManager()
