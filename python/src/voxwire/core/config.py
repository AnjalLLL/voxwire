import secrets
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

class Settings(BaseSettings):
    GEMINI_API_KEY: Optional[str] = None  # unset = echo mode
    GEMINI_MODEL: str = "gemini-2.5-flash-native-audio-preview-09-2025"

    PION_GRPC_URL: str = "localhost:50051"  # comma-separated for several SFUs; each room or call is pinned to one
    SFU_TIMEOUT_SECONDS: float = 5.0

    ELEVENLABS_API_KEY: Optional[str] = None
    ELEVENLABS_VOICE_ID: str = "21m00Tcm4TlvDq8ikWAM"

    STUN_SERVER: str = "stun:stun.l.google.com:19302"
    TURN_ENABLED: bool = False
    TURN_URL: str = ""
    TURN_USERNAME: str = ""
    TURN_CREDENTIAL: str = ""

    # Comma-separated API keys for the REST API. Empty = dev mode (no auth, loud warning).
    VOXWIRE_API_KEYS: str = ""
    # Signs per-call tokens. Empty = random per process (tokens die on restart); set it in production.
    VOXWIRE_SECRET: str = ""
    VOXWIRE_CORS_ORIGINS: str = "*"
    # Without API keys and a secret, `voxwire serve` binds to localhost only (or refuses a public --host).
    # VOXWIRE_DEV=1 allows it anyway: for local Docker and trying things out, never production.
    VOXWIRE_DEV: bool = False

    MAX_CONCURRENT_CALLS: int = 20
    MAX_CALL_SECONDS: int = 1800
    SILENCE_TIMEOUT_SECONDS: float = 0  # hang up after this long with no audio either way; 0 = off
    SESSION_TTL_SECONDS: int = 600
    SESSION_CREATE_PER_MINUTE: int = 60
    LOG_FORMAT: str = "text"  # "text" or "json"

    # Rooms
    MAX_ROOM_PARTICIPANTS: int = 500  # across all rooms on this server
    ROOM_EMPTY_TIMEOUT_SECONDS: int = 300  # default for rooms that don't set empty_timeout_seconds

    OPENAI_API_KEY: Optional[str] = None
    OPENAI_REALTIME_MODEL: str = "gpt-realtime"
    DEFAULT_PROVIDER: Optional[str] = None  # gemini / openai / echo; unset = first provider with a key

    WEBHOOK_URL: str = ""  # default events URL when a session doesn't set webhook_url
    RECORDINGS_DIR: str = ""  # empty = recording disabled
    DATA_DIR: str = "data"  # sqlite call log lives here

    # Phone calls (Twilio Media Streams)
    PUBLIC_URL: str = ""  # https://voice.example.com, reachable by Twilio
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_FROM_NUMBER: str = ""
    PHONE_SYSTEM_PROMPT: str = "You are a helpful assistant answering a phone call. Keep answers short."

    # TURN: static creds (TURN_USERNAME/CREDENTIAL) or time-limited ones from a shared secret (coturn use-auth-secret)
    TURN_SECRET: str = ""

    @property
    def api_keys(self) -> set[str]:
        return set(self.key_scopes)

    @property
    def key_scopes(self) -> dict[str, Optional[tuple[str, str]]]:
        """"key" or "key:organizationId=o1". A scoped key only creates and sees work whose metadata has that value."""
        out = {}
        for entry in self.VOXWIRE_API_KEYS.split(","):
            key, _, scope = entry.strip().partition(":")
            if key:
                field, _, value = scope.partition("=")
                out[key] = (field, value) if field and value else None
        return out

    @property
    def sfu_urls(self) -> list[str]:
        return [u.strip() for u in self.PION_GRPC_URL.split(",") if u.strip()]

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()

# Signs call tokens and webhook bodies. Random per process when unset (dev).
SECRET = (settings.VOXWIRE_SECRET or secrets.token_hex(32)).encode()
