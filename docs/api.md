# REST API

Every `/api/*` route needs `Authorization: Bearer <key>` when `VOXWIRE_API_KEYS` is set. The full schema is also served at `/docs` (Swagger) and `/openapi.json`.

## Sessions

### `POST /api/session`

| Field | Type | Notes |
|---|---|---|
| `system_prompt` | string | up to 20k characters |
| `provider` | `gemini` \| `openai` \| `echo` | default: the first one with a key. 422 if the provider isn't configured |
| `voice`, `model` | string | provider-specific, for example the Gemini voice `"Puck"` or OpenAI `"alloy"` |
| `ttl_seconds` | int | how long the session waits for its call (10–86400, default `SESSION_TTL_SECONDS`) |
| `metadata` | object | your own data, returned everywhere |
| `tools`, `tool_webhook_url` | list, url | see [Tools](tools-and-webhooks.md) |
| `webhook_url` | url | call events |
| `record` | bool | needs `RECORDINGS_DIR`. The browser gets a `recording` message so it can show an indicator |
| `language` | string | BCP-47 code such as `"ne-NP"` or `"en-US"`. Gemini gets it as `speech_config.language_code`; OpenAI uses the base code (`"ne"`) for transcription and detects the spoken language itself. Some Gemini native-audio models reject codes they don't support, which ends the call with 1011, so test your language and model together. Unset: the provider detects the language |
| `max_seconds` | int | end this call (code 4408) after this many seconds; capped by `MAX_CALL_SECONDS` |
| `tool_timeout_seconds` | number | how long a tool webhook may take (default 10, max 120) |
| `provider_api_key` | string | the caller's own Gemini or OpenAI key for this call; needs `provider` `"gemini"` or `"openai"`, and works even if the server has no key of its own. Kept in memory for the call only: never saved, logged, returned or sent to the browser. A wrong key ends the call with `ai_error`. Also accepted by `POST /api/room/{id}/agent` |

Returns the session plus `token`, `ice_servers` (and `signaling_url` when you use an SDK). Fails with 429 when you hit the rate limit (with a `Retry-After` header giving the seconds to wait) or the concurrent call limit.

### Other routes

| Method | Path | Notes |
|---|---|---|
| GET | `/api/session/{id}` | status, duration, provider, end_reason, metadata. Works for live and ended calls |
| GET | `/api/session/{id}/transcript` | `{transcript: [{role, text, t}]}` |
| GET | `/api/session/{id}/recording/{user\|ai}` | WAV |
| PATCH | `/api/session/{id}` | `{context}` tells the AI something mid-call (for example the page the student opened). It doesn't start a reply. Gemini looks up the latest 20 updates when a question is about what the user has open or is doing; put facts you know up front, such as their name, in `system_prompt`. `{metadata}` merges metadata. 409 for context before the call starts |
| DELETE | `/api/session/{id}` | ends a live call |
| GET | `/api/sessions` | Active and recent calls. `limit` applies only to `recent`, leaving `active` unchanged. The default is 50. Values above 500 are capped at 500 and values below 1 return HTTP 422. Filter by metadata: `?metadata.organizationId=o1` |
| GET | `/api/usage?days=30` | Call and minute totals. `days` sets the lookback period and defaults to 30. Values above 365 are capped at 365 and values below 1 return HTTP 422. Takes the same `metadata.<key>=<value>` filters, so you can count usage per tenant |
| POST | `/api/call` | outbound phone call, see [Phone](phone.md) |

## Rooms

See [Rooms](rooms.md) for the guide.

| Method | Path | Body / notes |
|---|---|---|
| POST | `/api/room` | `{key, name, max_participants (1–1000, default 50), metadata, webhook_url, empty_timeout_seconds}` → the room and `created`. With `key`, returns your active room with that key if there is one (find-or-create, safe to call from concurrent requests) |
| GET | `/api/rooms` | active rooms; filter with `?metadata.<key>=<value>` |
| GET | `/api/room/{id}` | status and `participants` (`identity, name, metadata, muted, muted_by_moderator, is_agent, joined_at, media, …`). `media` is each connection's state from the SFU: `{"pub": {"ice": "connected", "connection": "connected", "candidate_pair": "…"}, "sub": {…}}` |
| DELETE | `/api/room/{id}` | ends it for everyone (each browser gets `room_ended`, close 4000) |
| POST | `/api/room/{id}/token` | `{identity, name, can_publish, can_subscribe, is_moderator, ttl_seconds, metadata}` → `{token, expires_at, signaling_path, ice_servers}` |
| POST | `/api/room/{id}/participants/{identity}/mute` | `{muted: true}`; the SFU stops forwarding their audio |
| POST | `/api/room/{id}/participants/{identity}/remove` | disconnects them and revokes their pass for this room |
| POST | `/api/identities/{identity}/revoke` | every pass issued so far for this identity, in all your rooms, stops working, and it is disconnected (close 4403). Passes issued afterwards work → `{revoked_at, disconnected_from}` |
| POST | `/api/room/{id}/agent` | `POST /api/session` fields plus `{identity, name, listen: "push_to_talk" \| "always"}` → the agent's session |
| DELETE | `/api/room/{id}/agent` | removes the agent |

## Scoped API keys

`VOXWIRE_API_KEYS` entries can carry a scope: `key:organizationId=o1`. A scoped key stamps that value on the metadata of every session and room it creates, and gets 403 if you send a different one. Every key, scoped or not, only sees its own sessions and rooms, so a leaked scoped key can't touch other organizations' work.

## Health and metrics

| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | `{status, version, active_calls}`, no auth needed |
| GET | `/api/ready` | 200 `{status: "ready", sfus, sfus_up}` when every SFU answers over gRPC, 503 otherwise; no auth needed. For load balancers |
| GET | `/metrics` | Prometheus |

Errors are JSON: `{"detail": "…"}` with the HTTP status. An unexpected server error is a 500 with `{"detail": "internal server error", "code": "internal_error"}` (the cause is in the server log). The Python client raises `VoxwireError` with `status` and `retryable` (true for network errors, 429 and 5xx).
