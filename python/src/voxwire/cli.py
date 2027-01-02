"""`voxwire` command line: run the server or talk to one."""
import argparse
import json
import os
import sys

from voxwire import VoxwireClient, VoxwireError, __version__


def _metadata_pair(value):
    key, sep, val = value.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("metadata must be KEY=VALUE")
    return key, val


def main(argv=None):
    parser = argparse.ArgumentParser(prog="voxwire", description="Real-time voice AI calls over WebRTC.")
    parser.add_argument("--version", action="version", version=f"voxwire {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the Voxwire signaling/agent server")
    serve.add_argument("--host", help="default 0.0.0.0; 127.0.0.1 when VOXWIRE_API_KEYS or VOXWIRE_SECRET is unset")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")

    helps = {
        "health": "check a running server",
        "session": "create a call",
        "calls": "list active and recent calls",
        "rooms": "list active rooms",
        "usage": "show call and minute totals",
        "transcript": "fetch a call's transcript",
        "end": "end a live call",
        "recording": "download a call's recording as a WAV file",
    }
    for name in ("health", "session", "calls", "rooms", "usage", "transcript", "end", "recording"):
        p = sub.add_parser(name, help=helps[name])
        p.add_argument("--url", default=os.environ.get("VOXWIRE_URL") or "http://localhost:8000")
        p.add_argument("--api-key", default=os.environ.get("VOXWIRE_API_KEY"))
        if name in ("calls", "rooms", "usage"):
            p.add_argument("--metadata", action="append", type=_metadata_pair, metavar="KEY=VALUE",
                           help="filter by metadata (repeatable)")
        if name == "session":
            p.add_argument("--prompt", help="system prompt for the AI")
        elif name == "calls":
            p.add_argument("--limit", type=int, default=50, help="how many recent calls to return")
        elif name == "usage":
            p.add_argument("--days", type=int, default=30, help="how many days to total")
        elif name in ("transcript", "end"):
            p.add_argument("session_id", help="the call's session id")
        elif name == "recording":
            p.add_argument("session_id", help="the call's session id")
            p.add_argument("--side", choices=["user", "ai"], required=True, help="whose audio: the caller or the AI")
            p.add_argument("--output", required=True, help="where to write the WAV file, e.g. call.wav")

    args = parser.parse_args(argv)
    if args.cmd == "serve":
        import uvicorn  # server extra; imported lazily so the client stays light

        from voxwire.core.config import settings

        host = args.host or "0.0.0.0"
        unset = [n for n in ("VOXWIRE_API_KEYS", "VOXWIRE_SECRET") if not getattr(settings, n)]
        if unset and not settings.VOXWIRE_DEV and host not in ("127.0.0.1", "localhost", "::1"):
            if args.host:
                parser.error(f"{' and '.join(unset)} unset: refusing to listen on {host}. Set them, or "
                             "VOXWIRE_DEV=1 to run open on purpose.")
            host = "127.0.0.1"
            print(f"{' and '.join(unset)} unset: listening on 127.0.0.1 only (set VOXWIRE_DEV=1 to override).")
        uvicorn.run("voxwire.app:app", host=host, port=args.port, reload=args.reload)
        return
    try:
        client = VoxwireClient(args.url, api_key=args.api_key)
        if args.cmd == "health":
            out = client.health()
        elif args.cmd == "calls":
            out = client.list_sessions(args.limit, metadata=dict(args.metadata) if args.metadata else None)
        elif args.cmd == "rooms":
            out = client.list_rooms(metadata=dict(args.metadata) if args.metadata else None)
        elif args.cmd == "usage":
            out = client.usage(args.days, metadata=dict(args.metadata) if args.metadata else None)
        elif args.cmd == "transcript":
            out = client.get_transcript(args.session_id)
        elif args.cmd == "end":
            out = client.end_session(args.session_id)
        elif args.cmd == "recording":
            audio = client.get_recording(args.session_id, args.side)
            try:
                with open(args.output, "wb") as f:
                    f.write(audio)
            except OSError as error:
                print(f"Cannot write {args.output}: {error.strerror or error}", file=sys.stderr)
                raise SystemExit(1) from None
            print(f"wrote {len(audio)} bytes to {args.output}")
            return
        else:
            out = client.create_session(args.prompt)
    except VoxwireError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
