# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Tool webhooks now include the session's `metadata`, so your backend knows which user or tenant a tool call is for without looking it up.
- Live captions: the server sends `{"type": "transcript", role, text, final}` over the signaling WebSocket while people speak, and the JS SDK emits them as `call.on('transcript', fn)`.
- `language` on `POST /api/session` (BCP-47, e.g. `ne-NP`), passed to Gemini as the speech language code and to OpenAI as the transcription language.
- Per-tenant usage: `GET /api/usage` and `GET /api/sessions` filter by metadata (`?metadata.organizationId=o1`). `VoxwireClient.usage()` and `list_sessions()` take `metadata=`.
- `max_seconds` per session, a lower call limit than `MAX_CALL_SECONDS`, for web and phone calls.
- `tool_timeout_seconds` per session (default 10, max 120).
- The browser gets a `recording` message when the call is recorded (`call.on('recording', fn)`), so the UI can show an indicator.
- SFU: the UDP port range is set by `PION_UDP_PORT_MIN` / `PION_UDP_PORT_MAX`, and the SFU reads `STUN_SERVER` and `TURN_*` instead of always using Google STUN.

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
