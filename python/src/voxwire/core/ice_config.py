import base64
import hashlib
import hmac
import time

from voxwire.core.config import settings


def get_ice_config(ttl: int = 3600) -> dict:
    """ICE servers for the browser. With TURN_SECRET (coturn `use-auth-secret`), each call gets
    time-limited TURN credentials instead of one shared password."""
    servers = [{"urls": settings.STUN_SERVER}]
    if settings.TURN_ENABLED and settings.TURN_URL:
        # comma-separated, e.g. "turn:t.example.com:3478,turns:t.example.com:443?transport=tcp" for UDP-blocked networks
        urls = [u.strip() for u in settings.TURN_URL.split(",") if u.strip()]
        if settings.TURN_SECRET:
            username = f"{int(time.time()) + ttl}:voxwire"
            digest = hmac.new(settings.TURN_SECRET.encode(), username.encode(), hashlib.sha1).digest()
            servers.append({"urls": urls, "username": username,
                            "credential": base64.b64encode(digest).decode()})
        else:
            servers.append({"urls": urls, "username": settings.TURN_USERNAME,
                            "credential": settings.TURN_CREDENTIAL})
    return {"iceServers": servers}
