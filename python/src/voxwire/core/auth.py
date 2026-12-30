"""API-key auth and a per-key rate limit for the REST API."""
import logging
import math
import time
from collections import defaultdict, deque

from fastapi import Header, HTTPException

from voxwire.core.config import settings

logger = logging.getLogger(__name__)
_hits: dict[str, deque] = defaultdict(deque)


def require_api_key(authorization: str = Header(default="")) -> str:
    keys = settings.api_keys
    if not keys:
        return "dev"  # dev mode; app startup logs a warning
    key = authorization.removeprefix("Bearer ").strip()
    if key not in keys:
        raise HTTPException(401, "invalid or missing API key")
    return key


def rate_limit(key: str) -> None:
    """Sliding one-minute window per API key. shortcut: per-process memory, fine for one node."""
    window, now = _hits[key], time.monotonic()
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= settings.SESSION_CREATE_PER_MINUTE:
        # The oldest hit leaves the window at window[0] + 60; with no hits (limit 0) wait one window.
        wait = 60.0 if not window else max(1.0, 60.0 - (now - window[0]))
        raise HTTPException(
            429,
            "too many sessions created, slow down",
            headers={"Retry-After": str(math.ceil(wait))},
        )
    window.append(now)


def apply_scope(key: str, metadata: dict) -> dict:
    """Stamp a scoped key's metadata value on what it creates; refuse a different value."""
    scope = settings.key_scopes.get(key)
    if not scope:
        return metadata
    field, value = scope
    if field in metadata and str(metadata[field]) != value:
        raise HTTPException(403, f"this API key may only use metadata.{field} = {value!r}")
    return {**metadata, field: value}
