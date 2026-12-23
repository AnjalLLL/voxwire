"""Call log in SQLite (stdlib): ended calls survive restarts and feed /api/sessions and /api/usage.

shortcut: one local file; use Postgres when running several server nodes (plans phase 04).
"""
import json
import sqlite3
import time
from pathlib import Path
from typing import Optional

from voxwire.core.config import settings

_COLUMNS = ["session_id", "api_key", "channel", "provider", "status", "end_reason", "created_at",
            "started_at", "ended_at", "duration_seconds", "metadata", "transcript"]
_conn: Optional[sqlite3.Connection] = None


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        Path(settings.DATA_DIR).mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(Path(settings.DATA_DIR) / "voxwire.db", check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute(f"CREATE TABLE IF NOT EXISTS calls ({', '.join(_COLUMNS)}, PRIMARY KEY (session_id))")
        _conn.execute("CREATE INDEX IF NOT EXISTS calls_key_time ON calls (api_key, created_at)")
    return _conn


def reset(path_dir: str) -> None:
    """Point the store at another directory (tests)."""
    global _conn
    settings.DATA_DIR, _conn = path_dir, None


def save(s) -> None:
    row = (s.id, s.api_key, s.channel, s.provider, s.status, s.end_reason, s.created_at, s.started_at,
           s.ended_at, s.duration, json.dumps(s.metadata), json.dumps(s.transcript))
    with _db() as db:
        db.execute(f"INSERT OR REPLACE INTO calls VALUES ({', '.join('?' * len(_COLUMNS))})", row)


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["metadata"], d["transcript"] = json.loads(d["metadata"]), json.loads(d["transcript"])
    d.pop("api_key")
    return d


def get(session_id: str, api_key: str) -> Optional[dict]:
    r = _db().execute("SELECT * FROM calls WHERE session_id = ?", (session_id,)).fetchone()
    if r and (api_key == "dev" or r["api_key"] == api_key):
        return _row(r)
    return None


def _where(api_key: str, metadata: Optional[dict], extra: list[str] = (), args: tuple = ()) -> tuple[str, tuple]:
    """WHERE clause for this key's calls, optionally only those whose metadata matches (keys pre-validated)."""
    conds, args = list(extra), list(args)
    if api_key != "dev":
        conds.append("api_key = ?")
        args.append(api_key)
    for k, v in (metadata or {}).items():
        conds.append("CAST(json_extract(metadata, ?) AS TEXT) = ?")
        args += [f'$."{k}"', v]
    return ("WHERE " + " AND ".join(conds)) if conds else "", tuple(args)


def recent(api_key: str, limit: int = 50, metadata: Optional[dict] = None) -> list[dict]:
    where, args = _where(api_key, metadata)
    rows = _db().execute(f"SELECT * FROM calls {where} ORDER BY created_at DESC LIMIT ?", (*args, limit))
    return [_row(r) for r in rows]


def usage(api_key: str, days: int = 30, metadata: Optional[dict] = None) -> dict:
    since = time.time() - days * 86400
    where, args = _where(api_key, metadata, ["created_at >= ?"], (since,))
    per_day = _db().execute(
        f"SELECT date(created_at, 'unixepoch') AS day, COUNT(*) AS calls, "
        f"ROUND(SUM(duration_seconds) / 60.0, 2) AS minutes FROM calls {where} GROUP BY day ORDER BY day",
        args,
    ).fetchall()
    days_list = [dict(r) for r in per_day]
    return {
        "days": days,
        "calls": sum(d["calls"] for d in days_list),
        "minutes": round(sum(d["minutes"] or 0 for d in days_list), 2),
        "per_day": days_list,
    }


# ---- rooms (so a restart keeps them) and identity revocations ----

def _rooms_db() -> sqlite3.Connection:
    db = _db()
    db.execute("CREATE TABLE IF NOT EXISTS rooms (room_id PRIMARY KEY, api_key, room_key, status, ended_at, data)")
    # one active room per (API key, room key): find-or-create can't make two even across processes
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS rooms_key ON rooms (api_key, room_key) "
               "WHERE status = 'active' AND room_key IS NOT NULL")
    db.execute("CREATE TABLE IF NOT EXISTS revocations "
               "(api_key, identity, revoked_at, PRIMARY KEY (api_key, identity))")
    return db


def save_room(room_id: str, api_key: str, room_key: Optional[str], status: str, ended_at: Optional[float],
              data: dict) -> None:
    """Raises sqlite3.IntegrityError if another active room already has this room_key."""
    with _rooms_db() as db:
        db.execute("INSERT OR REPLACE INTO rooms VALUES (?, ?, ?, ?, ?, ?)",
                   (room_id, api_key, room_key, status, ended_at, json.dumps(data)))


def active_rooms() -> list[dict]:
    rows = _rooms_db().execute("SELECT data FROM rooms WHERE status = 'active'").fetchall()
    return [json.loads(r["data"]) for r in rows]


def prune_rooms(ended_before: float) -> None:
    with _rooms_db() as db:
        db.execute("DELETE FROM rooms WHERE status = 'ended' AND ended_at < ?", (ended_before,))


def revoke(api_key: str, identity: str, at: float) -> None:
    with _rooms_db() as db:
        db.execute("INSERT OR REPLACE INTO revocations VALUES (?, ?, ?)", (api_key, identity, at))
        db.execute("DELETE FROM revocations WHERE revoked_at < ?", (at - 86_400,))  # passes live <= 1 day


def revoked_at(api_key: str, identity: str) -> float:
    r = _rooms_db().execute("SELECT revoked_at FROM revocations WHERE api_key = ? AND identity = ?",
                            (api_key, identity)).fetchone()
    return r["revoked_at"] if r else 0.0
