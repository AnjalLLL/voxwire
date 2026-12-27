# Configuration

Set these in `.env` or as environment variables. A test checks this table against the defaults in `python/src/voxwire/core/config.py`.

| Variable | Default | Notes |
|---|---|---|
| `GEMINI_API_KEY` | `None` | unset = echo mode |
| `GEMINI_MODEL` | `"gemini-2.5-flash-native-audio-preview-09-2025"` |  |
| `PION_GRPC_URL` | `"localhost:50051"` | comma-separated for several SFUs; each new room or call goes to the least busy one and stays there |
| `SFU_TIMEOUT_SECONDS` | `5.0` |  |
| `ELEVENLABS_API_KEY` | `None` |  |
| `ELEVENLABS_VOICE_ID` | `"21m00Tcm4TlvDq8ikWAM"` |  |
| `STUN_SERVER` | `"stun:stun.l.google.com:19302"` | also read by the SFU |
| `TURN_ENABLED` | `False` | the SFU also uses `TURN_URL` (comma-separated URLs, e.g. a `turns:…:443?transport=tcp` one) |
| `TURN_URL` | `""` |  |
| `TURN_USERNAME` | `""` |  |
| `TURN_CREDENTIAL` | `""` |  |
| `VOXWIRE_API_KEYS` | `""` | comma-separated; `key:organizationId=o1` makes a [scoped key](api.md#scoped-api-keys) |
| `VOXWIRE_SECRET` | `""` |  |
| `VOXWIRE_CORS_ORIGINS` | `"*"` | set this to your web origins in production |
| `VOXWIRE_DEV` | `False` | without `VOXWIRE_API_KEYS` and `VOXWIRE_SECRET`, `voxwire serve` listens on 127.0.0.1 only and refuses a public `--host`. `1` runs open anyway: local development only |
| `MAX_CONCURRENT_CALLS` | `20` |  |
| `MAX_CALL_SECONDS` | `1800` |  |
| `MAX_ROOM_PARTICIPANTS` | `500` | across all rooms; over it, joins close with 4431 |
| `ROOM_EMPTY_TIMEOUT_SECONDS` | `300` | a room with nobody in it for this long ends |
| `SILENCE_TIMEOUT_SECONDS` | `0` | hang up after this long with no audio from either side; 0 = off |
| `SESSION_TTL_SECONDS` | `600` |  |
| `SESSION_CREATE_PER_MINUTE` | `60` |  |
| `LOG_FORMAT` | `"text"` | "text" or "json" |
| `OPENAI_API_KEY` | `None` |  |
| `OPENAI_REALTIME_MODEL` | `"gpt-realtime"` |  |
| `DEFAULT_PROVIDER` | `None` | gemini / openai / echo; unset = first provider with a key |
| `WEBHOOK_URL` | `""` | default events URL when a session doesn't set webhook_url |
| `RECORDINGS_DIR` | `""` | empty = recording disabled |
| `DATA_DIR` | `"data"` | SQLite call log and room records live here; keep it on a volume so rooms survive a restart |
| `PUBLIC_URL` | `""` | https://voice.example.com, reachable by Twilio |
| `TWILIO_ACCOUNT_SID` | `""` |  |
| `TWILIO_AUTH_TOKEN` | `""` |  |
| `TWILIO_FROM_NUMBER` | `""` |  |
| `PHONE_SYSTEM_PROMPT` | `"You are a helpful assistant answering a phone call. Keep answers short."` |  |
| `TURN_SECRET` | `""` | coturn `use-auth-secret`: browsers and the SFU get time-limited TURN credentials signed with it, instead of `TURN_USERNAME` / `TURN_CREDENTIAL` |

The SFU reads `PION_PUBLIC_IP`, the public IP it advertises in ICE candidates.

## SFU

The SFU container reads its own environment:

| Variable | Default | |
|---|---|---|
| `PION_PUBLIC_IP` | | the public IP browsers reach (required behind Docker/NAT) |
| `PION_UDP_PORT` | `5000` | every connection shares this one UDP port |
| `PION_TCP_PORT` | off | ICE over TCP on this port, for networks that block UDP |
| `STUN_SERVER`, `TURN_ENABLED`, `TURN_URL`, `TURN_SECRET`, `TURN_USERNAME`, `TURN_CREDENTIAL` | | same as the server's. `TURN_URL` can list several URLs, comma-separated. With `TURN_SECRET` the SFU signs its own credentials, like the server does for browsers |
