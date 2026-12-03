# Roomcast

Low-cost classroom content distribution for STMC: exam clock, main hall feed and live streams to any
classroom projector, controlled from Q-SYS and the in-room touch panel. It's built from a cheap player per room
(Raspberry Pi 4, Dell laptop or Wyse/OptiPlex thin client), one media server VM and a Q-SYS plugin.

**Core rule: the player outputs no video signal unless content has been requested.** While it is idle the
projector behaves exactly as it does today: its own auto source search still picks up a teacher's HDMI
laptop (through the in-room auto-switcher) or Miracast. When content is requested, the player turns its
output on and Q-SYS switches the projector to it. Turning the projector off clears the content.

```
                         ┌───────────────────────── media server VM ──────────────────────────┐
 Hall: IP250 RX ─HDMI─▶ encoder ──SRT──▶│ MediaMTX  rtsp://media:8554/hall                              │
 YouTube live ──────────── streamlink ─▶│           rtsp://media:8554/youtube   (pulled ONCE, copied)   │
 Test pattern (ffmpeg) ────────────────▶│           rtsp://media:8554/test                              │
                                        └──────────────────────────────┬────────────────────────────────┘
 Webserver: /examclock/, channels.json ────────────────┐               │ unicast RTSP/TCP, ~4–6 Mbps per room
                                                       ▼               ▼
 Q-SYS Core ── HTTP (token) ──▶  roomcastd on each classroom player (sway kiosk)
   │  Roomcast plugin            ├─ Chromium  → web channels, holding slide     (workspace 1)
   │                             ├─ mpv       → stream channels, HW decode     (workspace 2)
   │                             └─ HDMI output power ON only while content is requested
   └─ wiring ──▶ Epson plugin: "Select Projector Input" → HDMI;  projector power off → Stop
```

## Repository layout

| Path | What it is |
|---|---|
| `player/roomcastd.py` | Player daemon: HTTP API, output power, Chromium + mpv control, watchdog. Python 3.11 stdlib only |
| `player/install.sh` | Turns a minimal Debian / Pi OS Lite install into a Roomcast player |
| `player/config.example.toml` | Player config template (`/etc/roomcast/config.toml`) |
| `player/sway/config`, `player/systemd/` | Kiosk session and the user service that keeps the daemon running |
| `player/roomcastctl` | Command-line control (`roomcastctl play examclock`) |
| `server/install-server.sh` | Installs MediaMTX, the test pattern and the YouTube restream service |
| `server/mediamtx.yml` | Media server config (auth, ports, paths) |
| `server/channels.example.json` | Central channel list. Host it on the internal webserver |
| `qsys/roomcast.qplug` | Q-SYS plugin: per-room channel/play/stop, broadcast, projector wiring |
| `docs/DEPLOYMENT.md` | Step-by-step install: server, players, Q-SYS, hall encoder, network |
| `docs/TRIAL-PLAN.md` | Test checklist for the Pi 4 vs Latitude 5340 trial |
| `tests/` | Mock harnesses used during development (fake swaymsg, plugin logic test) |

## Why Chromium *and* mpv

- **Web content (exam clock, signage) → Chromium.** It's already a web page, renders sharply and uses almost
  no network bandwidth. The daemon switches pages through Chromium's local DevTools endpoint, so there's no restart.
- **Video (hall feed, live streams) → mpv.** It's a bare full-screen player with direct hardware decoding
  (VA-API on Intel, V4L2 on the Pi 4), RTSP over TCP and a JSON IPC socket. The daemon uses the socket to watch
  playback health and reconnect when a stream stalls. This is more efficient and much easier to supervise
  than video inside a browser tab. VLC would also work, but its remote control interface is clunkier and it
  tends to show interface elements and pop-ups.

While a stream is connecting or reconnecting, Chromium shows a branded holding slide ("Connecting to Main
Hall…"), so the room never sees a desktop, an error dialog or a frozen frame.

## Quick start

1. **Media server VM:** `sudo server/install-server.sh --publish-password '…'`
2. **Channel list:** copy `server/channels.example.json` to the webserver as `/roomcast/channels.json`
   and point the URLs at your hosts.
3. **Each player:** minimal Debian 13 (Latitude/Wyse) or Pi OS Lite 64-bit (Pi 4), then
   `sudo player/install.sh --room B12 --token '…' --channels-url http://webserver/roomcast/channels.json --hostname rc-b12`
   and reboot.
4. **Q-SYS:** install `qsys/roomcast.qplug`, then set the Channels URL, token and player hosts. Wire it to the Epson plugin.
5. Run the **trial plan** in `docs/TRIAL-PLAN.md`.

Full details: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Player API

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/status` | | State, channel, output, errors, stream stats (no token) |
| GET | `/channels` | | Channel list the player knows (no token) |
| POST | `/play` | `{"channel":"examclock"}` | Turns output on and shows the channel |
| POST | `/play` | `{"url":"rtsp://…","type":"stream"}` | Ad-hoc URL, for testing |
| POST | `/stop` | | Back to idle: output off |
| POST | `/reload-channels` | | Re-fetch channels.json |
| POST | `/output` | `{"on":true}` | Diagnostics only |
| GET | `/` | | Small control page for bench testing |

POST requests need the header `X-Roomcast-Token: <token>` (or `Authorization: Bearer <token>`).

States: `idle` → `connecting` → `playing`, and `reconnecting` (backoff 1, 2, 4… up to 30 s) when a stream drops or freezes.
