# voxwire (browser client)

The browser SDK for [Voxwire](https://github.com/AnjalLLL/voxwire), for real-time voice AI calls over WebRTC. It has no dependencies, is about 31 kB (about 9 kB gzipped), and ships with TypeScript types.

```bash
npm i voxwire
```

Your backend creates the session with its API key (see the [Python client](https://pypi.org/project/voxwire/) or the REST API). The browser only gets back `signaling_url` and `ice_servers`.

```js
import { connect } from 'voxwire';

const { signaling_url, ice_servers } = await fetch('/start-call', { method: 'POST' }).then(r => r.json());

const call = await connect(signaling_url, { iceServers: ice_servers });
document.querySelector('audio').srcObject = call.remoteStream;

call.on('ended', ({ reason }) => console.log('call ended:', reason)); // hangup, max_duration, call_limit…
call.on('transcript', ({ role, text, final }) => addCaption(role, text, final)); // live captions
call.on('recording', ({ active }) => showRecordingDot(active));             // the server is recording
muteButton.onclick = () => call.mute();   // toggles; returns the new state
hangupButton.onclick = () => call.hangup();
```

## Rooms

To talk to other people (and optionally an AI agent), join a room with a pass from your backend:

```js
import { joinRoom } from 'voxwire';

const { signaling_url, token, ice_servers } = await fetch('/room-pass', { method: 'POST' }).then(r => r.json());

const room = await joinRoom(signaling_url, { token, iceServers: ice_servers });
const audio = document.querySelector('audio');
room.on('track', ({ identity, track }) => {});   // one track per speaker; already-arrived tracks replay
room.on('participant_joined', p => console.log('joined:', p.identity));
room.on('disconnected', ({ reason }) => console.log('left:', reason));

leaveButton.onclick = () => room.leave();
```

See the [rooms guide](https://anjallll.github.io/voxwire/rooms/) for participants, muting, camera and screen sharing, and spatial audio.

## API

| | |
|---|---|
| `connect(url, { iceServers?, stream?, token?, timeoutMs? })` | Resolves with a `Call` once audio is flowing. Rejects if the server refuses the call or the connection fails. |
| `call.on('connected' \| 'track' \| 'ended' \| 'error' \| 'transcript' \| 'recording', fn)` | Subscribes to an event and returns an unsubscribe function. `transcript` gives `{ role, text, final }` live captions; `recording` gives `{ active }`. |
| `call.remoteStream` | The AI's audio as a `MediaStream`. |
| `call.mute(muted?)`, `call.muted` | Mutes or unmutes the microphone. |
| `call.hangup()` | Ends the call and releases the microphone. |
| `call.ended` | A promise that resolves with `{ reason, code }` when the call ends. |
| `joinRoom(url, { token?, getToken?, iceServers?, audio?, video?, simulcast?, defaultVideoQuality?, reconnect?, playAudio?, panner? })` | Joins a room; resolves with a `Room`. See the [rooms guide](https://anjallll.github.io/voxwire/rooms/). |

Pass `token: session.token` (with a `signaling_url` that has no `?token=`) to send the token in the first message instead of the URL.

End reasons: `hangup`, `ended_by_api`, `max_duration`, `silence`, `call_limit`, `invalid_token`, `unknown_session`, `server_error`, `ice_failed`, `timeout`, `disconnected`.

License: Apache-2.0
