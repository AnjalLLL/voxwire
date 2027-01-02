# Python SDK

```bash
pip install voxwire            # client only, no dependencies
pip install "voxwire[server]"  # the server too
```

```python
from voxwire import VoxwireClient, VoxwireError

vx = VoxwireClient("https://voice.example.com", api_key="…", timeout=10)
s = vx.create_session("You are helpful.", provider="openai", voice="alloy", metadata={"user": 42})
# or with your user's own key (used for this call only, never stored):
s = vx.create_session("You are helpful.", provider="gemini", provider_api_key=user_gemini_key)
s["signaling_url"], s["ice_servers"], s["token"]
vx.get_session(s["session_id"])     # status, duration…
vx.call("+15551234567", "Remind the patient about tomorrow 10:00.")  # outbound phone call; same options as create_session
vx.get_transcript(s["session_id"])  # {"session_id", "status", "transcript": [{role, text, t}]}
vx.get_recording(s["session_id"], "user")  # a WAV file as bytes; side is "user" or "ai"; needs record=True
vx.end_session(s["session_id"])     # hang up
vx.health()
vx.list_sessions(limit=20)          # {"active": [...], "recent": [...]}
vx.usage(days=7)                    # calls, minutes, per_day
```

Rooms (see [Rooms](rooms.md)):

```python
room = vx.create_room("Physics 101", key="course-c1", max_participants=40, metadata={"courseId": "c1"})  # find-or-create
p = vx.room_token(room["room_id"], identity="u1", name="Asha", is_moderator=False)  # token, signaling_url, ice_servers
vx.list_rooms({"courseId": "c1"}); vx.get_room(room["room_id"])
vx.mute_participant(room["room_id"], "u1"); vx.remove_participant(room["room_id"], "u1")
vx.revoke_identity("u1")  # all passes issued so far for u1, in every room, stop working
vx.add_agent(room["room_id"], "You are the tutor.", listen="push_to_talk"); vx.remove_agent(room["room_id"])
vx.end_room(room["room_id"])
vx.update_session(s["session_id"], context="The student opened chapter 3.")
vx.usage(days=30, metadata={"organizationId": "o1"})   # per tenant
```

`create_session` takes the same fields as [`POST /api/session`](api.md). Errors raise `VoxwireError`.

## CLI

```bash
voxwire serve --port 8000
voxwire health --url http://localhost:8000
voxwire session --prompt "Be brief." --api-key …
voxwire calls --limit 20 --api-key …
voxwire rooms --api-key …
voxwire usage --days 7 --api-key …
voxwire calls --metadata organizationId=o1 --metadata tier=pro --api-key …
voxwire usage --metadata organizationId=o1 --api-key …
voxwire rooms --metadata organizationId=o1 --metadata tier=pro --api-key …
voxwire transcript <session_id> --api-key …
voxwire end <session_id> --api-key …   # end a live call and print the JSON response
voxwire recording <session_id> --side user --output call.wav --api-key …   # side: user or ai
```

Use repeatable `--metadata KEY=VALUE` options with `calls`, `rooms` and `usage` to filter by multiple metadata fields. Values may contain `=`.

The client commands (`health`, `session`, `calls`, `rooms`, `usage`, `transcript`, `end`, and `recording`) use `VOXWIRE_URL` and `VOXWIRE_API_KEY` as defaults. Explicit `--url` and `--api-key` flags take precedence. If `VOXWIRE_URL` is unset or empty, the URL defaults to `http://localhost:8000`. `VOXWIRE_API_KEY` is the client key, distinct from the server's `VOXWIRE_API_KEYS`.
