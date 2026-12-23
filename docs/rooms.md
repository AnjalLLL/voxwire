# Rooms

A room is a long-lived space where people talk to each other, with voice, camera and screen share, and optionally an AI agent that everyone hears. A session, by contrast, is one caller talking to the AI.

Your backend decides who may join which room. It holds the API key, creates rooms, and gives each person a short-lived **room pass** (a token). The browser joins with the pass. The SFU forwards each person's audio and video to the others as separate tracks. It doesn't decode or mix them, so you can set each voice's volume yourself, for example from how far apart two avatars stand.

## From your backend

```python
from voxwire import VoxwireClient

vx = VoxwireClient("https://voice.example.com", api_key="…")
room = vx.create_room("Physics 101", key="course-c1", max_participants=40,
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

`key` makes creating a room find-or-create: if your API key already has an active room with that key, you get it back (`"created": false`) instead of a second one, even when two people arrive at the same moment. Without `key`, every call creates a new room.

Rooms are saved in `DATA_DIR`, so a restart or redeploy keeps them: people's browsers rejoin with their passes, and a room nobody rejoins ends after its empty timeout. An AI agent in the room is not restored; add it again.

## In the browser

```js
import { joinRoom } from 'voxwire';

const room = await joinRoom(signalingUrl, {
  getToken: () => fetch('/my-backend/room-pass').then(r => r.json()).then(p => p.token), // or token: '…'
  iceServers, audio: true,
});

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
room.on('local_audio_failed', ({ reason }) => {});     // mic_denied | no_device | device_error: you joined as a listener

room.mute(true);
await room.enableCamera(true);
await room.shareScreen(true);
room.setVideoQuality(trackSid, 'low');                 // high | medium | low | off (pause)
room.leave();
```

A `track` or `local_audio_failed` listener added after `joinRoom()` resolves first gets what already happened, so tracks from people who were in the room before you are never missed.

A blocked or missing microphone doesn't fail the join: you are in the room as a listener, `room.localAudioError` says why, and `local_audio_failed` fires. Ask again later with a new join, or explain to the person how to allow the microphone.

`room.droppedTracks` counts remote tracks the SDK could not match to a participant (it also logs a `voxwire:` console warning for each). It should always be 0; if it isn't, please report it.

**Volume and spatial audio.** With `playAudio: true` the SDK plays everyone itself through Web Audio (don't also add `<audio>` elements), and you can set each voice:

```js
const room = await joinRoom(url, { getToken, playAudio: true, panner: { refDistance: 50, rolloffFactor: 1 } });
room.setVolume('student-7', 0.3);                     // 0..1, smoothed
room.setListenerPosition({ x: me.x, y: me.y });       // where you are
room.setPosition('student-7', { x: 120, y: 40 });     // where they are: quieter with distance, from their side
```

`panner` sets the `PannerNode` options (`refDistance`, `maxDistance`, `rolloffFactor`, `distanceModel`), in the same units as your positions. Create or join the room from a click so the browser lets the audio start.

After a short network drop the SDK rejoins and emits `reconnecting`, then `reconnected`. With `getToken` it fetches a fresh pass for every attempt, so a pass that expired during the outage is no problem; with `token` it reuses the same one. It doesn't retry after a final close (removed, room ended, invalid pass, room full).

The first join also retries what is temporary (a network error, a server error, `getToken` throwing), up to `joinAttempts` (default 3) within `timeoutMs`. If it still fails, `joinRoom()` rejects with an error carrying `code` (the close code), `reason` and `retryable`:

```js
try {
  await joinRoom(url, { getToken });
} catch (e) {
  // e.reason: invalid_token | room_full | server_full | unknown_room | removed | token_error | server_error | disconnected | timeout
  show(e.retryable ? 'Could not connect. Try again in a moment.' : `Can't join: ${e.reason}`);
}
```

For `token_error`, `e.cause` is what your `getToken` threw.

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

When someone loses access altogether (left the organization, unenrolled), revoke the identity: every pass issued so far for it, in all of your API key's rooms, stops working, and it is disconnected wherever it is. Passes you issue later work again.

```python
vx.revoke_identity("student-7")
```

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

## Debugging media

`GET /api/room/{id}` shows, for each participant, the state of both connections as the SFU sees them: `media.pub` (what they send) and `media.sub` (what they receive), with `ice`, `connection` and the selected `candidate_pair`. The SFU logs the same changes (`[room …] alice pub ice connected (local) udp4 host … <-> (remote) …`). If `ice` never reaches `connected`, media can't get through: check `PION_PUBLIC_IP`, the media port, and TURN.

## Testing with real browsers

[`js/e2e/two-browsers.mjs`](https://github.com/AnjalLLL/voxwire/blob/main/js/e2e/two-browsers.mjs) puts two headless Chromium browsers in a room and checks that each one hears the other. To capture a microphone headless with Playwright:

- use full Chromium: `chromium.launch({ channel: 'chromium' })`. The default headless shell can't capture (`NotSupportedError`);
- grant the permission through Playwright, `browser.newContext({ permissions: ['microphone'] })`. It ignores `--use-fake-ui-for-media-stream`;
- add `--use-fake-device-for-media-stream`, which gives a microphone that beeps.

To hear a remote track in Web Audio (an `AnalyserNode`, say), Chrome also needs it playing in a muted `<audio>` element.

[`js/e2e/room-bench.mjs`](https://github.com/AnjalLLL/voxwire/blob/main/js/e2e/room-bench.mjs) uses the same recipe to load a server with many bot participants; see [Sizing](self-hosting.md#sizing).
