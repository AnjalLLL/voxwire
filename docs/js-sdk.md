# JavaScript SDK

```bash
npm i voxwire
```

```js
import { connect } from 'voxwire';

const call = await connect(signalingUrl, { iceServers });  // from your backend
audio.srcObject = call.remoteStream;

call.on('ended', ({ reason, code }) => {});
call.on('transcript', ({ role, text, final }) => {});  // live captions
call.on('recording', ({ active }) => {});             // show a recording indicator
call.mute();          // toggle, returns the new muted state
call.hangup();
await call.ended;
```

| Option | Default | |
|---|---|---|
| `iceServers` | Google STUN | pass `session.ice_servers` |
| `stream` | asks for the mic | use your own `MediaStream` (it won't be stopped on hangup) |
| `timeoutMs` | 15000 | reject if audio isn't flowing by then |

Pass `token: session.token` (and a `signaling_url` without `?token=`) to send the token in the first message instead of the URL.

Events: `connected`, `track` (the remote `MediaStream`), `transcript` (`{role, text, final}`: live captions), `recording` (`{active}`), `ended`, `error`.

End reasons: `hangup`, `ended_by_api`, `max_duration`, `silence`, `call_limit`, `invalid_token`, `unknown_session`, `server_error`, `ice_failed`, `timeout`, `disconnected`.

There's a full working page in [`examples/voice-agents`](https://github.com/AnjalLLL/voxwire/tree/main/examples/voice-agents).

## Rooms

`joinRoom(signalingUrl, { token | getToken, iceServers, audio, video, simulcast, defaultVideoQuality, reconnect, playAudio, panner })` joins a room with a pass from your backend. See [Rooms](rooms.md) for the events and methods. TypeScript types ship with the package.
