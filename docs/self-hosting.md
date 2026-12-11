# Self-hosting

## Single server

```bash
curl -O https://raw.githubusercontent.com/AnjalLLL/voxwire/main/deploy/docker-compose.yml
cat > .env <<ENV
GEMINI_API_KEY=…
PION_PUBLIC_IP=203.0.113.10
VOXWIRE_API_KEYS=$(openssl rand -hex 24)
VOXWIRE_SECRET=$(openssl rand -hex 32)
VOXWIRE_CORS_ORIGINS=https://app.example.com
ENV
docker compose up -d
```

Open port **5000** on your firewall, UDP and TCP, for media. Every call and room shares that one UDP port, so the port count doesn't limit how many people connect. TCP is the fallback for networks that block UDP. Many school and office networks allow only 443, so run TURN with a `turns:…:443?transport=tcp` URL for those (the `turn` profile below).

## Profiles

| Profile | Adds | You need |
|---|---|---|
| `https` | Caddy with automatic Let's Encrypt for the API and WSS | `DOMAIN` set, and ports 80/443 open. Download `deploy/Caddyfile` |
| `turn` | coturn with time-limited credentials | `TURN_SECRET`, `TURN_ENABLED=true`, `TURN_URL=turn:<domain>:3478`, and `deploy/turnserver.conf` |
| `monitoring` | Prometheus scraping `/metrics`, and Grafana on :3001 | `deploy/prometheus.yml` |

```bash
DOMAIN=voice.example.com docker compose --profile https --profile turn up -d
```

TURN is what makes calls work behind strict corporate networks and some mobile carriers.

## Sizing

**AI calls.** Run `scripts/loadtest.py` against your server to measure session setup. The concurrent call limit is `MAX_CONCURRENT_CALLS`. Each call holds one connection to the AI provider, so provider rate limits usually hit before CPU does.

**Rooms.** The SFU forwards packets without decoding them, so the limit is mostly outgoing bandwidth. Each participant receives every other participant's audio at about 40 kbit/s (Opus plus overhead), so the SFU sends roughly:

- audio: `participants × (others in the room) × 40 kbit/s`. For 100 people in five rooms of 20, that is 100 × 19 × 40 kbit/s ≈ 76 Mbit/s.
- video: for each viewer, the layer it asked for: about 150 kbit/s low, 500 kbit/s medium and 1.5 Mbit/s high per camera, and up to 2.5 Mbit/s per screen share.

In our test, 8 people in one room with 3 cameras on `low` took 570–620 kbit/s each. With `js/e2e/room-bench.mjs`, 40 audio participants in 4 rooms (3 speaking in each) had no packet loss, and the SFU used about a third of one CPU core (one machine, no real network between bots and SFU). Measure your own deployment the same way:

```bash
cd js && npm i --no-save playwright && npx playwright install chromium
VOXWIRE_URL=https://voice.example.com VOXWIRE_API_KEY=… node e2e/room-bench.mjs --rooms 4 --people 25 --speakers 3 --seconds 60
```

It reports join time, packet loss and jitter as the bots received them, and the SFU's own counters from `/metrics`. Watch the SFU's CPU (`docker stats`) while it runs. The bots are browsers, so the machine running them usually runs out of CPU first; split big runs over several machines. `--per-browser 5` spreads the bots over several Chromium processes: one Chromium gives at most 16 fake microphones (the rest fail with `NotReadableError`, and the bench says so). `--throttle 4` slows every bot's CPU 4x, like a slow phone. The `audio tracks` line shows where a missing track stopped: not offered by the server, dropped by the SDK, or offered but not flowing. An agent in a room costs more than plain forwarding, because the SFU decodes every voice it listens to.

**More SFUs.** List them all in `PION_GRPC_URL=sfu1:50051,sfu2:50051`. Each new room or call goes to the SFU with the fewest, and stays there for its whole life. Every SFU needs its own public IP and media port. The Python server keeps who is connected in memory, so run one server process in front of the SFUs. Room records are saved in `DATA_DIR`, so put it on a volume.

## Checklist

- [ ] `VOXWIRE_API_KEYS` and `VOXWIRE_SECRET` set (without them the server won't listen publicly)
- [ ] `DATA_DIR` on a volume, so the call log and rooms survive restarts
- [ ] HTTPS (the `https` profile, or your own proxy)
- [ ] `VOXWIRE_CORS_ORIGINS` set to your web origins (the default `*` is for development)
- [ ] `PION_PUBLIC_IP` set to the public IP, and port 5000 open (UDP and TCP)
- [ ] scoped API keys (`key:organizationId=…`) if one key serves several tenants
- [ ] TURN for users behind strict NAT
- [ ] your load balancer checks `/api/ready` (503 when the server can't reach an SFU). Both images have a Docker `HEALTHCHECK`, so `docker compose ps` shows an unhealthy server or SFU
