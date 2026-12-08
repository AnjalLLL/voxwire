# Rooms

A room is a long-lived space where people talk to each other, with voice, camera and screen share, and optionally an AI agent that everyone hears. A session, by contrast, is one caller talking to the AI.

Your backend decides who may join which room. It holds the API key, creates rooms, and gives each person a short-lived **room pass** (a token). The browser joins with the pass. The SFU forwards each person's audio and video to the others as separate tracks. It doesn't decode or mix them, so you can set each voice's volume yourself, for example from how far apart two avatars stand.

## From your backend

```python
from voxwire import VoxwireClient

vx = VoxwireClient("https://voice.example.com", api_key="…")
room = vx.create_room("Physics 101", max_participants=40,
                      metadata={"organizationId": "o1", "courseId": "c1"},
                      webhook_url="https://api.example.com/voxwire/events")

# per person, after your own checks (membership, enrolment, role):
p = vx.room_token(room["room_id"], identity=user.id, name=user.name,
                  is_moderator=user.is_teacher, can_publish=True, ttl_seconds=3600)
# give the browser p["signaling_url"], p["token"], p["ice_servers"]
```

| Pass option | Default | |
|---|---|---|
| `identity` | required | your user ID. Joining again with the same identity replaces the first connection |
| `name`, `metadata` | | shown to the other participants |
| `can_publish` | true | false = listen only. The SFU drops anything the browser sends anyway |
| `can_subscribe` | true | false = the participant receives no one |
| `is_moderator` | false | may mute and remove others from the browser |
| `ttl_seconds` | 3600 | the pass can be reused (to reconnect) until it expires |

## In the browser

```js
import { joinRoom } from 'voxwire';

const room = await joinRoom(signalingUrl, { token, iceServers, audio: true });

room.participants;                       // Map<identity, { name, muted, audioTrack, videoTrack, screenTrack, … }>
room.on('participant_joined', p => {});
room.on('participant_left', ({ identity }) => {});
room.on('track', ({ identity, track, kind, source, trackSid }) => {
  // one MediaStreamTrack per speaker and source (microphone / camera / screen / agent)
  const el = document.createElement(kind);
  el.srcObject = new MediaStream([track]);
  el.autoplay = true;
});
room.on('track_unpublished', ({ identity, trackSid }) => {});
room.on('active_speakers', identities => {});           // loudest first
room.on('muted', ({ identity, by }) => {});            // by: the identity, or "moderator"
room.on('connection_quality', qualities => {});        // { identity: excellent | good | poor | lost }
room.on('reconnecting', () => {}); room.on('reconnected', () => {});
room.on('disconnected', ({ reason }) => {});           // left, room_ended, removed, replaced, …

room.mute(true);
await room.enableCamera(true);
await room.shareScreen(true);
room.setVideoQuality(trackSid, 'low');                 // high | medium | low | off (pause)
room.leave();
```

For spatial audio, route each `track` through your own Web Audio graph (a `GainNode` or `PannerNode` per identity) instead of an `<audio>` element.

After a short network drop the SDK rejoins with the same pass and emits `reconnecting`, then `reconnected`. It doesn't retry after a final close (removed, room ended, invalid pass, room full).

## Video

- Cameras are sent in three qualities (simulcast): quarter, half and full resolution, at up to 150 kbit/s, 500 kbit/s and 1.5 Mbit/s. Each viewer gets one layer: `high` by default. Call `setVideoQuality(trackSid, 'low')` for thumbnails, or `'off'` for videos that are off screen. `joinRoom(url, { defaultVideoQuality: 'low' })` starts every video low. In a big class, ask for `high` only for the one or two videos shown large.
- Chrome sends fewer layers for small cameras (two at 640×480), so `low` and `medium` may give the same layer.
- Screen share is a second video track with `source: 'screen'`, sent at up to 2.5 Mbit/s without simulcast.
- The SFU asks the sender for a keyframe whenever a viewer joins, resumes or changes layer, so new viewers see video at once. It answers viewers' NACKs from its own buffer.

Measured with headless Chrome, fake devices, and everything on one machine: 8 people with 3 cameras on `low` downloaded 570–620 kbit/s each, and a late joiner saw the camera within 0.6 s.

## Moderation

From your backend:

```python
vx.mute_participant(room_id, "student-7")          # the SFU stops forwarding their audio
vx.mute_participant(room_id, "student-7", muted=False)
vx.remove_participant(room_id, "student-7")         # disconnected; their pass stops working for this room
```

or from a moderator's browser: `room.muteParticipant(identity)` and `room.removeParticipant(identity)`.

A moderator mute holds until a moderator lifts it, even if the person leaves and rejoins. Muting yourself only turns your microphone off. After a removal you can let the person back in by issuing a new pass.

## An AI agent in the room

```python
vx.add_agent(room_id, "You are the physics tutor. Answer briefly.",
             identity="tutor", name="Tutor", listen="push_to_talk",
             language="ne-NP", tools=[…], tool_webhook_url="https://api.example.com/voxwire/tools")
vx.remove_agent(room_id)
```

The agent is a participant everyone hears. The SFU decodes and mixes the audio of the people the agent is listening to and sends it to the AI, and the AI's reply is forwarded like anyone's track (`source: 'agent'`).

- `listen: "push_to_talk"` (default): the agent hears only people holding the talk button. In the browser, call `room.talkToAgent(true)` on press and `room.talkToAgent(false)` on release. This stops it answering every conversation in the room.
- `listen: "always"`: it hears everyone.

The agent runs as a session: it takes the same options as `POST /api/session`, counts toward `MAX_CONCURRENT_CALLS`, and appears in `/api/sessions` and the usage numbers. Its metadata is the room's metadata plus `room_id`. Captions go to everyone in the room as `transcript` events. User lines carry the `identity` of who spoke: the person holding the talk button, or the loudest speaker in `always` mode.

## Webhooks

Set `webhook_url` on the room, or `WEBHOOK_URL` for the server. Events are signed and retried like call events, and every event carries `room_id` and `room_metadata`.

| Event | When | Extra data |
|---|---|---|
| `room.started` | room created | the room |
| `participant.joined` | someone joined | `participant` |
| `participant.left` | someone left or was removed | `participant`, `duration_seconds` |
| `room.ended` | deleted, or empty for `empty_timeout_seconds` | the room, `reason` (`api` or `empty`) |

`participant.joined` and `participant.left` come in pairs, so you can record attendance from them.

## Limits

| | |
|---|---|
| `max_participants` per room | default 50, up to 1000. One more closes with **4430** |
| `MAX_ROOM_PARTICIPANTS` across the server | default 500. Over it closes with **4431** |
| `empty_timeout_seconds` | default `ROOM_EMPTY_TIMEOUT_SECONDS` (300). The countdown starts at creation and whenever the room empties |

All close codes are listed in the [protocol](protocol.md#rooms).
