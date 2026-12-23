# WebSocket signaling protocol

The SDKs handle this for you. This page is for writing your own client.

Connect to `/ws/signaling/{session_id}?token={token}`, then exchange JSON messages:

| Direction | Message |
|---|---|
| client → server | `{"type": "offer", "sdp": "<SDP>"}`, sent once |
| server → client | `{"type": "answer", "sdp": "<SDP>"}` |
| client → server | `{"type": "ice-candidate", "candidate": RTCIceCandidateInit}` |
| server → client | `{"type": "transcript", "role": "user" \| "ai", "text": "…", "final": false}`: live captions. The same line is re-sent with more text while `final` is false, and once with `final: true` when the next line starts. The last line of a call is not re-sent as final |
| server → client | `{"type": "recording", "active": true}`, after the answer, when the call is recorded |

Ignore message types you don't know: new ones may be added.

Media is a single audio track in each direction (Opus).

## Close codes

| Code | Meaning |
|---|---|
| 1000 | normal hangup |
| 1011 | server error (the AI provider failed, or the media server is unavailable) |
| 4000 | ended through `DELETE /api/session/{id}` |
| 4401 | missing or invalid token |
| 4404 | unknown, expired or already-used session |
| 4408 | `MAX_CALL_SECONDS` reached |
| 4409 | `SILENCE_TIMEOUT_SECONDS` reached |
| 4429 | concurrent call limit reached |

The token can also come as the first message, `{"type": "auth", "token": "…"}`, instead of in the URL, so proxies and access logs never record it. The JS SDK does this when you pass `connect(url, { token })`.

## Rooms

Connect to `/ws/room/{room_id}` (no token in the URL) and send the join first:

```json
{"type": "join", "token": "<room pass>", "protocol": 1}
```

`protocol` is the version of this message set. A server that doesn't speak it closes with 4400, so an old client fails cleanly instead of half-working. The server answers:

```json
{"type": "joined", "protocol": 1, "room_id": "…", "room_name": "…", "room_metadata": {},
 "participant": {"identity": "…", "can_publish": true, "muted_by_moderator": false, …},
 "participants": [{"identity": "…", "name": "…", "muted": false, "is_agent": false, …}],
 "agent_listen": null}
```

Each participant has **two peer connections**. On `pub` the client offers what it sends and the server answers. On `sub` the server offers what the client receives and the client answers. Only one side ever offers on each, so offers never collide, and tracks come and go without reconnecting. Every SDP and ICE message names its `target`. Candidates trickle both ways and can arrive before the description they belong to, so queue them until it is set.

| Direction | Message |
|---|---|
| client → server | `{"type": "offer", "target": "pub", "sdp", "sources": {"<mid>": "microphone" \| "camera" \| "screen"}}`. Send it again whenever you add or remove a track, after the previous answer arrives |
| server → client | `{"type": "answer", "target": "pub", "sdp"}` |
| server → client | `{"type": "offer", "target": "sub", "sdp", "tracks": {"<mid>": {"track_sid", "identity", "kind", "source"}}}`. Use `tracks` to label what `ontrack` gives you (match `event.transceiver.mid`) |
| client → server | `{"type": "answer", "target": "sub", "sdp"}` |
| both | `{"type": "ice-candidate", "target": "pub" \| "sub", "candidate": RTCIceCandidateInit}` |
| client → server | `{"type": "set_quality", "track_sid", "quality": "high" \| "medium" \| "low" \| "off"}` |
| client → server | `{"type": "mute", "muted": true}`: tells the others. Disable your track yourself |
| client → server | `{"type": "agent_talk", "active": true}`: push-to-talk to the room's agent |
| moderator → server | `{"type": "mute_participant", "identity", "muted"}`, `{"type": "remove_participant", "identity"}` |
| server → client | `participant_joined {participant}`, `participant_left {identity}` |
| server → client | `track_published` / `track_unpublished {track_sid, identity, kind, source}` |
| server → client | `muted` / `unmuted {identity, by}`: `by` is the identity, or `"moderator"` |
| server → client | `active_speakers {identities}` (loudest first, from the RTP audio-level extension) |
| server → client | `connection_quality {qualities: {identity: "excellent" \| "good" \| "poor" \| "lost"}}` (from each sender's packet loss) |
| server → client | `transcript {role, identity, text, final}`: the agent's captions |
| server → client | `removed`, `room_ended {reason}`, then the socket closes |
| server → client | `error {message}` |

Publish cameras with simulcast encodings whose `rid`s are `q`, `h` and `f` (low to high). Ignore message types you don't know.

| Code | Meaning |
|---|---|
| 4000 | the room ended (`DELETE`, or empty too long) |
| 4001 | the same identity joined from another connection |
| 4400 | unsupported `protocol` version |
| 4401 | missing, invalid, expired or wrong-room pass |
| 4403 | removed by a moderator, or this pass or its identity was revoked |
| 4404 | unknown or ended room |
| 4430 | the room is full (`max_participants`) |
| 4431 | the server is at `MAX_ROOM_PARTICIPANTS` |
| 1011 | the media server is unavailable |
