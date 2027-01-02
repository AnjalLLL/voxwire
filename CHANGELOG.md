# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- The Python CLI can list active rooms with `voxwire rooms`, including repeatable `--metadata KEY=VALUE` filters.

### Fixed
- Dashboard: round total call duration before splitting into minutes and seconds so values like 59.6s and 119.7s render as `1m 0s` and `2m 0s` instead of `0m 60s` and `1m 60s`.
- Python client: timeouts waiting for a response or reading the body, dropped or truncated connections (`IncompleteRead`, `BadStatusLine`, `OSError`), and non-JSON responses (such as a proxy login page) now raise `VoxwireError` instead of raw stdlib exceptions. Timeouts and incomplete/dropped responses have `status=None` (`retryable=True`) and omit raw response bytes; non-JSON responses keep the HTTP status (`retryable=False` for 2xx) and omit the response body. Errors reading an HTTP error response body keep the original HTTP status and close the response.

### Security
- The `voice-agents` example served any file it could read, such as `.env`, to anyone who could reach its port. It now serves only the SDK folder. The server and the published packages were not affected. If you ran the example on a shared network, replace the keys on that machine.

## [0.8.0] - 2026-12-30

### Added
- The Python client has `get_recording(session_id, side)`, and the CLI has `voxwire recording <session_id> --side user|ai --output call.wav`, to download a call's recording as a WAV file. If the file can't be written, the command prints an error and exits with status 1.
- REST API: 429 responses from the session rate limit send a `Retry-After` header with the seconds to wait.
- Dashboard: add a `Waiting` option to the Status filter so sessions created but not yet joined can be filtered directly.
- Python CLI: `calls` and `usage` accept repeatable `--metadata KEY=VALUE` filters.
- Python package: `verify_signature(body, header, secret)` checks an incoming `X-Voxwire-Signature` header.
- The Python CLI can end a live call with `voxwire end <session_id>`.
- Dashboard: show each speaker's `identity` label in room transcripts when present (falling back to `AI` / `Caller`).
- Dashboard: show the time of each transcript line as `m:ss` before the speaker, when the transcript has a `t` value.
- JSON logs now include a formatted traceback for exceptions, with call tokens redacted.
- Dashboard: calls can be opened with Space as well as Enter, and each session cell now holds a real button so screen readers announce that the row can be opened.
- The Python client has `call(to, system_prompt=None, **options)`, which starts an outbound phone call through `POST /api/call`.

### Changed
- JS SDK: a `track` listener added to a `Call` after `connect()` now gets the remote stream that already arrived, once, in a microtask.
- The REST API reference now documents the defaults and bounds for `limit` on `/api/sessions` and `days` on `/api/usage`.
- The JS SDK README now documents rooms (`joinRoom`) with an example, the `transcript` and `recording` events, the `token` option, the `silence` end reason, and the current bundle size.

### Removed
- The unused ElevenLabs TTS stub, its two settings, and the unused float PCM conversion helpers. Old `.env` files with these settings still load.

### Fixed
- JS SDK: release the microphone when `connect()` fails during setup.

### Contributors
Thank you to the 7 people whose work is in this release:

- [mbogdanov](https://github.com/mbogdanov): `Retry-After`, late `track` listeners, `verify_signature`, transcript times, the npm page and opening calls from the keyboard ([#126](https://github.com/AnjalLLL/voxwire/pull/126), [#127](https://github.com/AnjalLLL/voxwire/pull/127), [#128](https://github.com/AnjalLLL/voxwire/pull/128), [#129](https://github.com/AnjalLLL/voxwire/pull/129), [#130](https://github.com/AnjalLLL/voxwire/pull/130), [#132](https://github.com/AnjalLLL/voxwire/pull/132))
- [Mehal Srivastava](https://github.com/MeHalogen): recordings and outbound calls in the Python client ([#105](https://github.com/AnjalLLL/voxwire/pull/105), [#106](https://github.com/AnjalLLL/voxwire/pull/106))
- [Akinwumi Michael](https://github.com/9jaDevo): CLI metadata filters and removing unused code ([#107](https://github.com/AnjalLLL/voxwire/pull/107), [#108](https://github.com/AnjalLLL/voxwire/pull/108))
- [adarshdesigner-in](https://github.com/adarshdesigner-in): dashboard Waiting filter and speaker names ([#103](https://github.com/AnjalLLL/voxwire/pull/103), [#104](https://github.com/AnjalLLL/voxwire/pull/104))
- [Chirag Dhunna](https://github.com/chiragdhunna): recording file errors and JSON log tracebacks ([#121](https://github.com/AnjalLLL/voxwire/pull/121), [#122](https://github.com/AnjalLLL/voxwire/pull/122))
- [Neorocket](https://github.com/Fzufixer): `voxwire end` and REST API docs ([#123](https://github.com/AnjalLLL/voxwire/pull/123), [#124](https://github.com/AnjalLLL/voxwire/pull/124))
- [Nishan Chaulagain](https://github.com/nishanchx): releasing the microphone when a call fails to start ([#120](https://github.com/AnjalLLL/voxwire/pull/120))

## [0.7.0] - 2026-12-28

### Changed
- A Python test now checks the configuration documentation table against setting defaults.
- The server's locked dependencies are updated, including google-genai 3.12 (from 2.8), grpcio 1.86 and aiohttp 3.14.5.

### Fixed
- Gemini: context added mid-call with `PATCH /api/session/{id}` now reaches the AI. Before, the API answered 200 but Gemini ignored it. The AI looks the context up when a question is about what the user has open or is doing, so an update never starts a reply or cuts one off.
- `GET /api/sessions` now excludes expired waiting sessions from the active session list.
- `GET /api/usage` counts only the caller's own active calls in `active_calls` when there is no metadata filter. Before, it counted every active call on the server, so another API key could see the number of calls of the others, and the number changed as soon as a filter was added. The `dev` key (no keys configured) still sees everything.
- REST API docs: add a `Health and metrics` heading and table header so `/api/health`, `/api/ready`, and `/metrics` render as a Markdown table.
- CLI client commands now print the `VoxwireError` message to stderr and exit with status 1 instead of showing a Python traceback; stdout stays empty on failure.
- Outbound calls: a network error or timeout reaching Twilio now returns 502 and finishes the session as `dial_failed`, instead of a generic 500 that left the session `waiting` until it expired.
- Outbound calls: an answer from Twilio that is not JSON, such as an HTML error page from a proxy, now returns 502 and finishes the session as `dial_failed`, instead of a generic 500 that left the session `waiting` until it expired. The HTTP status is logged and the body is not returned to the caller.
- `GET /api/sessions` and `GET /api/usage` now reject `limit` and `days` below 1 with HTTP 422 instead of passing negative values to SQLite, where a negative `LIMIT` means no limit. Existing upper caps are unchanged.
- Dashboard: opening a call now shows an error if loading fails, and no longer shows another call's data.
- The dashboard releases recording URLs when you open another call.

### Added
- Python client `get_transcript(session_id)` and CLI `voxwire transcript <session_id>` fetch a call's transcript (`GET /api/session/{id}/transcript`), with the same `--url`/`--api-key` options (and `VOXWIRE_URL`/`VOXWIRE_API_KEY` defaults) as the other client commands.
- Dashboard: the Channel filter has a Room option, so you can show only the calls of AI agents in rooms.
- The Python CLI reads `VOXWIRE_URL` and `VOXWIRE_API_KEY` as defaults for client commands; explicit flags take precedence.
- JS SDK: `room.droppedTracks` counts remote tracks that arrived on a mid no server offer named, and each one logs a `voxwire:` console warning. Before, they were dropped silently.
- `room-bench.mjs`: `--per-browser N` puts N bots in each Chromium process, `--throttle X` slows each bot's CPU X times, and it reports per audio track whether it was offered, delivered by the SDK, dropped, or flowing, and names speakers whose microphone failed.
- Docs: the phone guide now says barge-in stops Twilio-buffered audio, matching the `clear` event fix.

### Contributors
Thank you to the 13 people whose work is in this release:

- [Sophonie Sapeya Kanedja](https://github.com/sapeya-dev): phone guide ([#68](https://github.com/AnjalLLL/voxwire/pull/68))
- [Indra Prasetya](https://github.com/prascli): `limit` and `days` checks ([#69](https://github.com/AnjalLLL/voxwire/pull/69))
- [T sivapriya](https://github.com/sivapriya874): dashboard errors ([#70](https://github.com/AnjalLLL/voxwire/pull/70))
- [Rob McElvenny](https://github.com/cheenobi): CLI environment defaults ([#71](https://github.com/AnjalLLL/voxwire/pull/71))
- [Aditya Kumar Nath](https://github.com/Marzykun): dashboard Room filter ([#77](https://github.com/AnjalLLL/voxwire/pull/77))
- [Vuap12](https://github.com/Vuap12): call transcripts in the client and CLI ([#78](https://github.com/AnjalLLL/voxwire/pull/78))
- [Shaariff53](https://github.com/Shaariff53): Twilio network errors ([#79](https://github.com/AnjalLLL/voxwire/pull/79))
- [Akinwumi Michael](https://github.com/9jaDevo): CLI error messages ([#92](https://github.com/AnjalLLL/voxwire/pull/92))
- [Shrey Sharma](https://github.com/shreyXugsot): configuration docs test ([#93](https://github.com/AnjalLLL/voxwire/pull/93))
- [Mehal Srivastava](https://github.com/MeHalogen): per-key active calls and non-JSON Twilio answers ([#94](https://github.com/AnjalLLL/voxwire/pull/94), [#99](https://github.com/AnjalLLL/voxwire/pull/99))
- [adarshdesigner-in](https://github.com/adarshdesigner-in): REST API docs table ([#95](https://github.com/AnjalLLL/voxwire/pull/95))
- [Kavyansh Singh](https://github.com/kaz004): dashboard recordings memory ([#96](https://github.com/AnjalLLL/voxwire/pull/96))
- [Vaishnavi Sinha](https://github.com/Vaishnavi-020): expired sessions ([#97](https://github.com/AnjalLLL/voxwire/pull/97))

## [0.6.1] - 2026-12-11

### Fixed
- JS SDK: a remote track that arrives before its participant's `participant_joined` is kept, and `on('track')` replays it. When many people joined at once, some tracks were never stored, so a listener added after the join missed them. Audio played through `playAudio: true` was not affected.
- Landing page: the hero keeps its side padding on phones. `.hero` set the `padding` shorthand, which reset the left and right padding from `.wrap` to 0, so the text, buttons and install box touched the screen edge.

## [0.6.0] - 2026-12-10

### Added
- `GET /api/ready`: 200 when every SFU answers over gRPC, 503 otherwise. Both Docker images have a `HEALTHCHECK` (the server checks `/api/ready`, the SFU its gRPC port with `pion-sfu healthcheck`).
- `js/e2e/room-bench.mjs`: a room load test. Bot browsers publish a real microphone through the SFU and it reports join time, packet loss, jitter and the SFU's counters.
- `joinRoom()` retries a first join that failed for a temporary reason (network, server error, `getToken` throwing), up to `joinAttempts` (default 3), and rejects with `{code, reason, retryable}` (`JoinRoomError` in the types). A failing `getToken` is reported as `token_error`, with its error as `cause`.
- The Python client's `VoxwireError` has `status` and `retryable`.

### Changed
- The SFU signs time-limited TURN credentials from `TURN_SECRET` (coturn `use-auth-secret`), like the server does for browsers. Before, it only read the static `TURN_USERNAME` / `TURN_CREDENTIAL`.
- Unexpected server errors are JSON (`{"detail": "internal server error", "code": "internal_error"}`) instead of the plain text "Internal Server Error".

### Removed
- The unused `sfu/webrtc` package (a hard-coded STUN configuration nothing imported).

## [0.5.1] - 2026-12-08

### Fixed
- A room agent whose AI connection fails (a rejected `provider_api_key`, say) now ends with `ai_error` and leaves the room. Before, closing its socket cancelled its own cleanup, so the session stayed "active" forever and `DELETE` on the agent or the room changed nothing.
- Deleting a room, or its agent, ends the agent's session with reason `api` (it said `hangup`).
- If the connection to Gemini or OpenAI drops in the middle of a call, the call ends with `ai_error` (close 1011) instead of staying open in silence.
- Closing the AI connection can no longer raise or hang (5 s limit) and stop a session from being finished.

## [0.5.0] - 2026-12-08

### Added
- Find-or-create rooms: `POST /api/room` with `key` returns your active room with that key if there is one (`"created": false`), so two people arriving at once can't split a class into two rooms.
- Rooms survive a restart: room records (including removed passes and moderator mutes) are saved in `DATA_DIR`, and browsers rejoin the same room. AI agents are not restored.
- `POST /api/identities/{identity}/revoke` (Python: `revoke_identity`): every pass issued so far for an identity stops working in all your rooms, and it is disconnected. Passes now carry `iat`.
- `GET /api/room/{id}` shows each participant's `media`: ICE and connection state of both connections and the selected candidate pair. The SFU logs these changes.
- JS: `getToken` fetches a fresh pass for every join and rejoin, so reconnecting works after the pass expired.
- JS: `playAudio: true` plays the room through Web Audio, with `setVolume(identity, v)`, `setPosition(identity, {x, y, z})` and `setListenerPosition()` for distance-based, directional audio.
- JS: a blocked or missing microphone no longer leaves you silently stuck: you join as a listener, `room.localAudioError` is set and `local_audio_failed` fires (`mic_denied`, `no_device`, `device_error`). Same for the camera with `local_video_failed`.
- JS: a `track` listener added after `joinRoom()` resolves first gets the tracks that already arrived.
- Bring your own AI key: `provider_api_key` on `POST /api/session` and `POST /api/room/{id}/agent` uses the caller's own Gemini or OpenAI key for that call, even when the server has none. It stays in memory for the call only and is never saved, logged or returned.
- `js/e2e/two-browsers.mjs`: two real Chromium browsers in a room, checking that each hears the other; the headless recipe is in the rooms guide.

### Changed
- Without `VOXWIRE_API_KEYS` and `VOXWIRE_SECRET`, `voxwire serve` listens on 127.0.0.1 only, and refuses an explicit public `--host` (as the Docker image uses) unless `VOXWIRE_DEV=1`. The local `docker-compose.yml` sets it; production deployments must set the key and secret.
- The SFU opens its media ports at startup (and exits if it can't), instead of at the first connection.
- The server image is built in two stages and ships only the virtual environment: 349 MB instead of 432 MB, with no uv or build tools inside.

## [0.4.0] - 2026-12-08

### Added
- Tool webhooks now include the session's `metadata`, so your backend knows which user or tenant a tool call is for without looking it up.
- Live captions: the server sends `{"type": "transcript", role, text, final}` over the signaling WebSocket while people speak, and the JS SDK emits them as `call.on('transcript', fn)`.
- `language` on `POST /api/session` (BCP-47, e.g. `ne-NP`), passed to Gemini as the speech language code and to OpenAI as the transcription language.
- Per-tenant usage: `GET /api/usage` and `GET /api/sessions` filter by metadata (`?metadata.organizationId=o1`). `VoxwireClient.usage()` and `list_sessions()` take `metadata=`.
- `max_seconds` per session, a lower call limit than `MAX_CALL_SECONDS`, for web and phone calls.
- `tool_timeout_seconds` per session (default 10, max 120).
- The browser gets a `recording` message when the call is recorded (`call.on('recording', fn)`), so the UI can show an indicator.
- **Rooms**: people talking to each other. `POST /api/room`, `GET /api/rooms` (filter by metadata), `GET` / `DELETE /api/room/{id}`, and signed room passes from `POST /api/room/{id}/token` with `identity`, `can_publish`, `can_subscribe`, `is_moderator` and `ttl_seconds`. The SFU enforces the permissions. Joining again with the same identity replaces the first connection.
- The SFU forwards each participant's Opus RTP to the others without decoding it, as one track per speaker, labelled with the speaker's identity.
- Room signaling (protocol version 1): a publish and a subscribe peer connection per participant, server offers when tracks come and go (no reconnecting), and trickle ICE both ways. Events: `participant_joined`, `participant_left`, `track_published`, `track_unpublished`, `muted`, `unmuted`, `active_speakers` (from the RTP audio-level extension), `connection_quality`.
- Moderation: mute (enforced by the SFU) and remove, from the REST API or a moderator's browser. A removed participant's pass stops working for that room.
- Room webhooks: `room.started`, `room.ended`, `participant.joined`, `participant.left` (with `duration_seconds`).
- Limits: `max_participants` per room (close 4430), `MAX_ROOM_PARTICIPANTS` across the server (close 4431), and `empty_timeout_seconds` / `ROOM_EMPTY_TIMEOUT_SECONDS`.
- Video: cameras (VP8 or H.264) with simulcast. Each viewer picks `high` / `medium` / `low` / `off` per track. Also screen share as a second video track. The SFU requests keyframes for new or switching viewers and answers NACKs.
- AI agent in a room: `POST /api/room/{id}/agent`. The SFU mixes the voices the agent hears (push-to-talk or everyone) for the AI, and everyone hears the reply as a normal track. Captions name who spoke.
- JS SDK: `joinRoom()` with participants, a track per speaker, camera, screen share, video quality, moderation, push-to-talk, and automatic reconnect. TypeScript types included.
- Python SDK: `create_room`, `room_token`, `list_rooms`, `get_room`, `end_room`, `mute_participant`, `remove_participant`, `add_agent`, `remove_agent`, `update_session`.
- `PATCH /api/session/{id}`: add context for the AI mid-call, or merge metadata.
- The call token can be sent as the first WebSocket message (`{"type": "auth"}`, or `connect(url, { token })`) instead of in the URL.
- Scoped API keys: `VOXWIRE_API_KEYS=key:organizationId=o1` stamps and enforces that metadata value.
- Several SFUs: `PION_GRPC_URL` takes a comma-separated list. Each room or call is pinned to the least busy one.
- `/metrics`: rooms, room participants, and per-SFU packets, packet loss, bytes and jitter.
- The SFU reads `STUN_SERVER` and `TURN_*` instead of always using Google STUN. `TURN_URL` can list several URLs.

### Changed
- The SFU uses Pion v4 and puts all media on one UDP port (`PION_UDP_PORT`, default 5000) instead of one port per call in 5000–5100. `PION_TCP_PORT` adds ICE over TCP. **Publish port 5000 UDP (and TCP)** instead of the old range. The compose files are updated.
- The SFU reuses one resampler per call for the AI's audio instead of building one per chunk.
- SFU builds use the committed `go.sum` instead of fetching the latest Opus binding.

### Fixed
- Dashboard: the minutes-per-day chart now shows a bar for each of the last 30 days, with 0 for days without calls and today on the right. Before, it drew only the days that had calls, so a single day filled the whole card.

## [0.3.0] - 2026-11-29

### Added
- `voxwire calls` and `voxwire usage` CLI commands, backed by new `VoxwireClient.list_sessions()` and `usage()` methods.
- Dashboard: filter the calls table by status (all / active / ended) and channel (all / webrtc / phone), client-side.
- `SILENCE_TIMEOUT_SECONDS`: hang up with end reason `silence` when neither side has been audible for that long (off by default).

### Changed
- The FastAPI `on_event("startup")` hook is replaced by a `lifespan` handler, which removes the deprecation warning. Startup behaviour is unchanged.

### Fixed
- Phone calls: when the caller talks over the AI, Voxwire now sends Twilio a `clear` event so audio that was already buffered stops playing. The OpenAI client now reports barge-in (`input_audio_buffer.speech_started`) the same way Gemini does.
- When the SFU is unreachable, the signaling handler no longer makes a second `EndSession` call that could only time out. The WebSocket now closes right away.

## [0.2.0] - 2026-11-06

### Added
- Sessions now store `system_prompt`, `voice`, `model`, `ttl_seconds` and `metadata`, and the prompt is actually sent to the AI.
- `GET /api/session/{id}` returns the status (waiting / active / ended) and the call duration. `DELETE` hangs up a live call.
- API-key auth (`VOXWIRE_API_KEYS`) and per-call HMAC tokens (`VOXWIRE_SECRET`).
- Limits: `MAX_CONCURRENT_CALLS`, `MAX_CALL_SECONDS`, `SESSION_CREATE_PER_MINUTE`, `SESSION_TTL_SECONDS`.
- `SFU_TIMEOUT_SECONDS`: calls to the SFU time out, and the WebSocket closes with code 1011 when the SFU is unreachable, instead of hanging.
- Prometheus `/metrics`, JSON logs (`LOG_FORMAT=json`), tokens redacted from logs, and CORS origins setting (`VOXWIRE_CORS_ORIGINS`).
- `VoxwireClient.get_session()`, and `create_session(**options)`.
- Tests for the API, auth, the pipeline (echo) and the SFU session lifecycle.

- Providers: choose `gemini`, `openai` (OpenAI Realtime) or `echo` per session. Also `voice` and `model`.
- Tool calling: `tools` + `tool_webhook_url`. The AI calls your backend mid-call through signed webhooks.
- Live transcripts (`GET /api/session/{id}/transcript`) and optional WAV recordings (`record`, `RECORDINGS_DIR`).
- Call events `call.started`, `call.ended` and `transcript.ready`, signed and retried.
- Phone calls through Twilio Media Streams: inbound `/twilio/voice`, outbound `POST /api/call`.
- SQLite call log, plus `GET /api/sessions` and `GET /api/usage`. Each API key only sees its own calls.
- Dashboard (`web/dashboard.html`): usage, calls, transcripts, recordings.
- Time-limited TURN credentials (`TURN_SECRET`). Session create returns `ice_servers`.
- Deploy profiles: `https` (Caddy), `turn` (coturn), `monitoring` (Prometheus + Grafana).
- Browser SDK on npm: `npm i voxwire`.
- Docs site (MkDocs), the `examples/voice-agents` example, and `scripts/loadtest.py`.

### Changed
- **Breaking:** the signaling WebSocket now requires a session created through `POST /api/session` and its `?token=`. Random session IDs are rejected.
- `/api/health` no longer exposes the SFU address. It now returns `version` and `active_calls`.

## [0.1.0] - 2026-11-06

### Added
- First public release, under the name Voxwire (previously Parley).
- `voxwire` Python package: a dependency-free `VoxwireClient`, the `voxwire` CLI, and the server behind the `[server]` extra.
- Docker images for the server and the SFU, plus a production compose file in `deploy/`.
- Echo mode for testing without a Gemini API key.
