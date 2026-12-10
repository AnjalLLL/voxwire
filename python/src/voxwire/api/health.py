from fastapi import APIRouter
from fastapi.responses import JSONResponse, PlainTextResponse

from voxwire import __version__
import asyncio

from voxwire.core.config import settings
from voxwire.core.rooms import rooms
from voxwire.core.session_manager import sessions
from voxwire.services.pion_client import PionClient

router = APIRouter()


@router.get("/api/health")
async def health_check():
    return {"status": "ok", "version": __version__, "active_calls": sessions.active_count()}


async def _sfu_stats(url: str) -> dict:
    pion = PionClient(url)
    pion.timeout = 2
    try:
        return await pion.room_control("stats")
    except Exception:
        return {}
    finally:
        await pion.close()


@router.get("/api/ready")
async def ready():
    """Readiness: 200 when every SFU answers over gRPC, 503 otherwise (for load balancers and HEALTHCHECK)."""
    stats = await asyncio.gather(*(_sfu_stats(u) for u in settings.sfu_urls))
    up = sum(1 for st in stats if st)  # counts only: SFU addresses are internal
    ok = up == len(stats)
    return JSONResponse({"status": "ready" if ok else "sfu_unreachable", "sfus": len(stats), "sfus_up": up},
                        status_code=200 if ok else 503)


SFU_METRICS = [  # (stats key, metric name, type)
    ("rooms", "voxwire_sfu_rooms", "gauge"),
    ("participants", "voxwire_sfu_participants", "gauge"),
    ("packets_received", "voxwire_sfu_packets_received", "gauge"),
    ("packets_lost", "voxwire_sfu_packets_lost", "gauge"),
    ("bytes_received", "voxwire_sfu_bytes_received", "gauge"),
    ("bytes_sent", "voxwire_sfu_bytes_sent", "gauge"),
    ("jitter_seconds", "voxwire_sfu_jitter_seconds", "gauge"),
]


@router.get("/metrics", response_class=PlainTextResponse)
async def metrics():
    """Prometheus text format. shortcut: hand-written counters; switch to prometheus-client if we need histograms.

    The voxwire_sfu_* packet and byte values are totals over the connections open right now, so they
    can drop when people leave: use them as gauges (for bitrate, a rate() over a busy room is close enough).
    """
    urls = settings.sfu_urls
    stats = await asyncio.gather(*(_sfu_stats(u) for u in urls))
    lines = []
    for key, name, typ in SFU_METRICS:
        lines.append(f"# TYPE {name} {typ}")
        lines += [f'{name}{{sfu="{u}"}} {st[key]}' for u, st in zip(urls, stats) if key in st]
    lines.append("# TYPE voxwire_sfu_up gauge")
    lines += [f'voxwire_sfu_up{{sfu="{u}"}} {1 if st else 0}' for u, st in zip(urls, stats)]
    active_rooms = [r for r in rooms.all() if r.status == "active"]
    return (
        "# TYPE voxwire_rooms gauge\n"
        f"voxwire_rooms {len(active_rooms)}\n"
        "# TYPE voxwire_room_participants gauge\n"
        f"voxwire_room_participants {rooms.participant_count()}\n"
        + "\n".join(lines) + "\n" +
        "# TYPE voxwire_active_calls gauge\n"
        f"voxwire_active_calls {sessions.active_count()}\n"
        "# TYPE voxwire_calls_total counter\n"
        f"voxwire_calls_total {sessions.calls_total}\n"
        "# TYPE voxwire_ai_errors_total counter\n"
        f"voxwire_ai_errors_total {sessions.ai_errors_total}\n"
        "# TYPE voxwire_call_duration_seconds_sum counter\n"
        f"voxwire_call_duration_seconds_sum {sessions.call_seconds_sum}\n"
    )
