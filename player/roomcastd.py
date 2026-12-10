#!/usr/bin/env python3
"""
roomcastd - classroom content player daemon.

Runs inside a sway kiosk session and owns everything that appears on the
classroom display:

  * Chromium (kiosk)  - web channels (exam clock, signage pages, holding slide)
  * mpv               - stream channels (hall feed, YouTube restream, test)
  * sway output power - the display output is OFF unless content is requested,
                        so the projector's own auto source search keeps working

Control is a small HTTP API (normally driven by Q-SYS):

  GET  /status              current state (no token needed)
  GET  /channels            channel list
  POST /play                {"channel": "examclock"}  or  {"url": "...", "type": "web|stream"}
  POST /stop                back to idle (output off)
  POST /reload-channels     re-fetch channels.json
  POST /output              {"on": true|false}   (diagnostics only)
  GET  /                    tiny control page for testing
  GET  /holding?msg=...     local holding slide (used by Chromium)

Python 3.11+ standard library only. No pip installs.
"""

from __future__ import annotations

import argparse
import hmac
import html
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "0.2.1"
log = logging.getLogger("roomcastd")

WS_WEB = "1"
WS_VIDEO = "2"
INTERNAL_PANEL_PREFIXES = ("eDP", "LVDS", "DSI")

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

DEFAULTS: dict = {
    "room": {"name": socket.gethostname()},
    "api": {"bind": "0.0.0.0", "port": 8080, "token": ""},
    "channels": {
        "url": "",
        "refresh_seconds": 300,
        "cache": "/var/lib/roomcast/channels.json",
    },
    "display": {
        "output": "auto",            # "auto" = first non-internal output, or e.g. "HDMI-A-1"
        "disable_internal": True,     # turn off laptop panels (eDP/LVDS/DSI)
        "preload_channel": "",       # web channel kept loaded in Chromium while idle
        "reconcile_seconds": 5,
    },
    "chromium": {
        "binary": "auto",
        "debug_port": 9222,
        "profile_dir": "/var/lib/roomcast/chromium",
        "fresh_profile": True,
        "ozone_platform": "wayland",
        "extra_args": [],
    },
    "mpv": {
        "binary": "mpv",
        "hwdec": "auto-safe",
        "audio_device": "hdmi",       # "hdmi" = connected HDMI/DP port, found at playback
        "volume": 100,
        "extra_args": [],
    },
    "watchdog": {
        "connect_timeout": 20,
        "stall_seconds": 10,
        "max_backoff": 30,
    },
    "heartbeat": {"url": "", "seconds": 30},
    "sway": {"swaymsg": "swaymsg"},
    "local_channels": {},
}


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | None) -> dict:
    cfg = DEFAULTS
    if path and Path(path).exists():
        with open(path, "rb") as f:
            cfg = deep_merge(DEFAULTS, tomllib.load(f))
    elif path:
        log.warning("config %s not found, using defaults", path)
    return cfg


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Sway (display output power + workspaces)
# --------------------------------------------------------------------------- #

class Sway:
    def __init__(self, cfg: dict):
        self.bin = cfg["sway"]["swaymsg"]
        self.output_cfg = cfg["display"]["output"]
        self.disable_internal = cfg["display"]["disable_internal"]
        self._power_cmd = "power"   # sway >= 1.8; falls back to "dpms" on 1.7

    def _run(self, *args: str, timeout: float = 5) -> subprocess.CompletedProcess:
        return subprocess.run([self.bin, *args], capture_output=True, text=True, timeout=timeout)

    def cmd(self, command: str) -> bool:
        try:
            r = self._run(command)
        except Exception as e:  # noqa: BLE001
            log.error("swaymsg %r failed: %s", command, e)
            return False
        ok = r.returncode == 0
        if ok and r.stdout.strip().startswith("["):
            try:
                ok = all(item.get("success", False) for item in json.loads(r.stdout))
            except json.JSONDecodeError:
                pass
        if not ok:
            log.debug("swaymsg %r -> rc=%s %s %s", command, r.returncode, r.stdout.strip(), r.stderr.strip())
        return ok

    def outputs(self) -> list[dict]:
        try:
            r = self._run("-t", "get_outputs", "-r")
            return json.loads(r.stdout) if r.returncode == 0 else []
        except Exception as e:  # noqa: BLE001
            log.debug("get_outputs failed: %s", e)
            return []

    @staticmethod
    def is_internal(name: str) -> bool:
        return name.startswith(INTERNAL_PANEL_PREFIXES)

    def target_output(self, outputs: list[dict]) -> dict | None:
        if self.output_cfg != "auto":
            return next((o for o in outputs if o.get("name") == self.output_cfg), None)
        external = [o for o in outputs if not self.is_internal(o.get("name", ""))]
        return external[0] if external else None

    @staticmethod
    def power_state(o: dict) -> bool | None:
        if "power" in o:
            return bool(o["power"])
        if "dpms" in o:
            return bool(o["dpms"])
        return None

    def set_power(self, name: str, on: bool) -> bool:
        state = "on" if on else "off"
        if self.cmd(f"output {name} {self._power_cmd} {state}"):
            return True
        # sway 1.7 (Debian 12 / Pi OS Bookworm) only knows "dpms"
        alt = "dpms" if self._power_cmd == "power" else "power"
        if self.cmd(f"output {name} {alt} {state}"):
            log.info("using 'output ... %s' for output power", alt)
            self._power_cmd = alt
            return True
        log.error("could not set output %s %s", name, state)
        return False

    def disable_internal_panels(self, outputs: list[dict]) -> None:
        if not self.disable_internal:
            return
        for o in outputs:
            name = o.get("name", "")
            if self.is_internal(name) and o.get("active", False):
                log.info("disabling internal panel %s", name)
                self.cmd(f"output {name} disable")

    def workspace(self, ws: str) -> None:
        self.cmd(f"workspace number {ws}")


# --------------------------------------------------------------------------- #
# Chromium (web channels) - controlled through the DevTools HTTP endpoints
# --------------------------------------------------------------------------- #

class Chromium:
    def __init__(self, cfg: dict):
        c = cfg["chromium"]
        self.bin = self._find_binary(c["binary"])
        self.port = int(c["debug_port"])
        self.profile_dir = Path(c["profile_dir"])
        self.fresh_profile = bool(c["fresh_profile"])
        self.ozone = c["ozone_platform"]
        self.extra = list(c["extra_args"])
        self.proc: subprocess.Popen | None = None
        self.current_url: str | None = None

    @staticmethod
    def _find_binary(name: str) -> str:
        if name != "auto":
            return name
        for cand in ("chromium", "chromium-browser", "google-chrome"):
            path = shutil.which(cand)
            if path:
                return path
        return "chromium"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, url: str) -> None:
        self.stop()
        if self.fresh_profile and self.profile_dir.exists():
            shutil.rmtree(self.profile_dir, ignore_errors=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            self.bin,
            "--kiosk",
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.port}",
            "--no-first-run",
            "--noerrdialogs",
            "--disable-infobars",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-features=Translate,TranslateUI,MediaRouter",
            "--autoplay-policy=no-user-gesture-required",
            "--check-for-update-interval=31536000",
            "--disable-component-update",
            "--password-store=basic",
            "--disable-pinch",
            "--overscroll-history-navigation=0",
        ]
        if self.ozone:
            args.append(f"--ozone-platform={self.ozone}")
        args += self.extra
        args.append(url)
        log.info("starting chromium: %s", self.bin)
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        self.current_url = url
        # wait for DevTools to come up so navigate() works straight away
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and self.alive():
            if self._pages() is not None:
                return
            time.sleep(0.25)
        log.warning("chromium DevTools not reachable yet")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            _terminate(self.proc, "chromium")
        self.proc = None

    def _devtools(self, path: str, method: str = "GET", timeout: float = 3):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode() or "null"
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body

    def _pages(self) -> list[dict] | None:
        try:
            return [t for t in self._devtools("/json/list") if t.get("type") == "page"]
        except Exception:  # noqa: BLE001
            return None

    def navigate(self, url: str) -> bool:
        """Open url in a new tab, focus it, close the old ones. No WebSocket needed."""
        if not self.alive():
            self.start(url)
            return self.alive()
        if url == self.current_url:
            return True
        old = self._pages() or []
        try:
            new = self._devtools("/json/new?" + urllib.parse.quote(url, safe=":/?&=#%+,;@~"), method="PUT")
            self._devtools(f"/json/activate/{new['id']}")
            for t in old:
                try:
                    self._devtools(f"/json/close/{t['id']}")
                except Exception:  # noqa: BLE001
                    pass
            self.current_url = url
            return True
        except Exception as e:  # noqa: BLE001
            log.error("chromium navigate failed (%s) - restarting chromium", e)
            self.start(url)
            return self.alive()


# --------------------------------------------------------------------------- #
# mpv (stream channels) - controlled through its JSON IPC socket
# --------------------------------------------------------------------------- #

class Mpv:
    def __init__(self, cfg: dict, runtime_dir: Path):
        m = cfg["mpv"]
        self.bin = m["binary"]
        self.hwdec = m["hwdec"]
        self.audio_device = m["audio_device"]
        self.volume = int(m["volume"])
        self.extra = list(m["extra_args"])
        self.sock = runtime_dir / "roomcast-mpv.sock"
        self.current_audio: str | None = None
        self.proc: subprocess.Popen | None = None
        self._req = 0

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, url: str, low_latency: bool = False, extra: list[str] | None = None) -> None:
        self.stop()
        try:
            self.sock.unlink()
        except FileNotFoundError:
            pass
        args = [
            self.bin,
            "--no-config",
            "--no-terminal",
            "--fs",
            f"--input-ipc-server={self.sock}",
            f"--hwdec={self.hwdec}",
            "--osc=no",
            "--osd-level=0",
            "--cursor-autohide=always",
            "--input-default-bindings=no",
            "--input-vo-keyboard=no",
            "--idle=no",
            "--keep-open=no",
            "--network-timeout=15",
            f"--volume={self.volume}",
        ]
        if url.startswith("rtsp://") or url.startswith("rtsps://"):
            args.append("--rtsp-transport=tcp")
        if low_latency:
            args.append("--profile=low-latency")
        dev = self.audio_device
        if dev == "hdmi":
            dev = detect_hdmi_audio()
            if not dev:
                log.warning("no connected HDMI/DP audio output found - using mpv default audio")
        if dev and dev != "auto":
            args.append(f"--audio-device={dev}")
        self.current_audio = dev or "auto"
        args += self.extra + (extra or [])
        args += ["--", url]
        log.info("starting mpv: %s", url)
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            _terminate(self.proc, "mpv")
        self.proc = None

    def get(self, prop: str, timeout: float = 1.0):
        """Return an mpv property, or None if unavailable."""
        self._req += 1
        rid = self._req
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(self.sock))
                s.sendall((json.dumps({"command": ["get_property", prop], "request_id": rid}) + "\n").encode())
                buf = b""
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try:
                            msg = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("request_id") == rid:
                            return msg.get("data") if msg.get("error") == "success" else None
        except (OSError, socket.timeout):
            return None
        return None


def detect_hdmi_audio(run=subprocess.run, asound: Path = Path("/proc/asound")) -> str | None:
    """
    Find the ALSA device for the HDMI/DP port that has a display connected.

    Intel (HDA and SOF) cards expose one PCM per HDMI/DP pin plus a jack control
    "HDMI/DP,pcm=N Jack" that is "on" only for the connected port - so we pick that PCM.
    Raspberry Pi: vc4hdmi0 (the HDMI0 port next to the power socket).
    Returns an mpv --audio-device value, or None to leave mpv on its default.
    """
    cards = []
    for d in sorted(asound.glob("card[0-9]*")):
        try:
            cards.append((d.name[4:], (d / "id").read_text().strip()))
        except OSError:
            continue
    for _num, cid in cards:
        if cid.startswith("vc4hdmi"):
            return f"alsa/hdmi:CARD={cid},DEV=0"
    for num, cid in cards:
        try:
            out = run(["amixer", "-c", num, "controls"], capture_output=True, text=True, timeout=3).stdout
        except Exception:  # noqa: BLE001
            continue
        for m in re.finditer(r"numid=(\d+),iface=CARD,name='HDMI/DP,pcm=(\d+) Jack'", out):
            numid, pcm = m.groups()
            try:
                val = run(["amixer", "-c", num, "cget", f"numid={numid}"],
                          capture_output=True, text=True, timeout=3).stdout
            except Exception:  # noqa: BLE001
                continue
            if re.search(r"^\s*: values=on", val, re.M):
                return f"alsa/plughw:CARD={cid},DEV={pcm}"
    return None


def _terminate(proc: subprocess.Popen, name: str) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        log.warning("%s did not exit, killing", name)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


# --------------------------------------------------------------------------- #
# Channels
# --------------------------------------------------------------------------- #

class Channels:
    def __init__(self, cfg: dict):
        c = cfg["channels"]
        self.url = c["url"]
        self.refresh = int(c["refresh_seconds"])
        self.cache = Path(c["cache"])
        self.local = cfg.get("local_channels", {}) or {}
        self.remote: dict = {}
        self.source = "none"
        self.last_fetch = 0.0
        self.lock = threading.Lock()
        self._load_cache()

    @staticmethod
    def _validate(data) -> dict:
        chans = data.get("channels", data) if isinstance(data, dict) else {}
        out = {}
        for cid, ch in chans.items():
            if not isinstance(ch, dict) or ch.get("type") not in ("web", "stream") or not ch.get("url"):
                log.warning("ignoring invalid channel %r", cid)
                continue
            out[str(cid)] = {"name": ch.get("name", cid), **ch}
        return out

    def _load_cache(self) -> None:
        try:
            self.remote = self._validate(json.loads(self.cache.read_text()))
            self.source = "cache"
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("channel cache unreadable: %s", e)

    def fetch(self) -> bool:
        self.last_fetch = time.monotonic()
        if not self.url:
            return False
        try:
            with urllib.request.urlopen(self.url, timeout=5) as r:
                raw = r.read()
            chans = self._validate(json.loads(raw))
        except Exception as e:  # noqa: BLE001
            log.warning("channel fetch from %s failed: %s", self.url, e)
            return False
        with self.lock:
            self.remote = chans
            self.source = "remote"
        try:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache.with_suffix(".tmp")
            tmp.write_bytes(raw)
            tmp.replace(self.cache)
        except OSError as e:
            log.warning("could not write channel cache: %s", e)
        log.info("loaded %d channels from %s", len(chans), self.url)
        return True

    def due(self) -> bool:
        return bool(self.url) and time.monotonic() - self.last_fetch > self.refresh

    def all(self) -> dict:
        with self.lock:
            merged = dict(self.remote)
        merged.update(self._validate(self.local))
        return merged

    def get(self, cid: str) -> dict | None:
        return self.all().get(cid)


# --------------------------------------------------------------------------- #
# Player state machine
# --------------------------------------------------------------------------- #

class Player:
    """
    States:
      idle          output off, nothing playing (Chromium sits on the preload page)
      playing       content on screen
      connecting    stream requested, holding slide shown until first frames arrive
      reconnecting  stream dropped or stalled, holding slide shown, retrying with backoff
    """

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.room = cfg["room"]["name"]
        self.api_port = int(cfg["api"]["port"])
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
        self.sway = Sway(cfg)
        self.chromium = Chromium(cfg)
        self.mpv = Mpv(cfg, runtime)
        self.channels = Channels(cfg)
        self.wd = cfg["watchdog"]
        self.lock = threading.RLock()
        self.started = time.monotonic()

        self.state = "idle"
        self.channel_id: str | None = None
        self.channel: dict | None = None
        self.output_on = False
        self.output_actual = "unknown"
        self.since = now_iso()
        self.retries = 0
        self.last_error = ""
        self.stream_stats: dict = {}

        # stream health tracking
        self._stream_started = 0.0
        self._last_pos = None
        self._last_progress = 0.0
        self._next_retry = 0.0

        self._last_reconcile = 0.0
        self._last_heartbeat = 0.0
        self._stop_evt = threading.Event()

    # ----- helpers ---------------------------------------------------------- #

    def holding_url(self, msg: str) -> str:
        q = urllib.parse.urlencode({"msg": msg, "room": self.room})
        return f"http://127.0.0.1:{self.api_port}/holding?{q}"

    def preload_url(self) -> str:
        pid = self.cfg["display"]["preload_channel"]
        ch = self.channels.get(pid) if pid else None
        if ch and ch["type"] == "web":
            return ch["url"]
        return self.holding_url("")

    def _set_state(self, state: str) -> None:
        if state != self.state:
            log.info("state %s -> %s (%s)", self.state, state, self.channel_id)
            self.state = state
            self.since = now_iso()

    def _set_output(self, on: bool) -> None:
        self.output_on = on
        self._reconcile_output(force=True)

    def _reconcile_output(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._last_reconcile < self.cfg["display"]["reconcile_seconds"]:
            return
        self._last_reconcile = time.monotonic()
        outputs = self.sway.outputs()
        self.sway.disable_internal_panels(outputs)
        target = self.sway.target_output(outputs)
        if target is None:
            self.output_actual = "absent"
            return
        actual = Sway.power_state(target)
        if actual is None or actual != self.output_on:
            if self.sway.set_power(target["name"], self.output_on):
                actual = self.output_on
        self.output_actual = "unknown" if actual is None else ("on" if actual else "off")

    # ----- public actions (called from HTTP threads) ------------------------ #

    def boot(self) -> None:
        with self.lock:
            self.output_on = False
            self._reconcile_output(force=True)
            self.sway.workspace(WS_WEB)
        if self.channels.url:
            self.channels.fetch()
        with self.lock:
            self.chromium.start(self.preload_url())

    def play(self, channel_id: str | None = None, adhoc: dict | None = None) -> tuple[bool, str]:
        with self.lock:
            if adhoc:
                ch = {"name": adhoc.get("name", "Ad-hoc"), "type": adhoc.get("type", "stream"),
                      "url": adhoc["url"], "low_latency": bool(adhoc.get("low_latency", False))}
                cid = "_adhoc"
            else:
                ch = self.channels.get(channel_id or "")
                cid = channel_id
                if ch is None:
                    return False, f"unknown channel '{channel_id}'"
            self.channel_id, self.channel = cid, ch
            self.retries = 0
            self.last_error = ""
            if ch["type"] == "web":
                self._play_web(ch)
            else:
                self._play_stream(ch)
            return True, "ok"

    def stop(self) -> None:
        with self.lock:
            self.sway.workspace(WS_WEB)
            self._set_output(False)
            self.mpv.stop()
            self.channel_id, self.channel = None, None
            self.retries = 0
            self.last_error = ""
            self._set_state("idle")
            self.chromium.navigate(self.preload_url())

    def force_output(self, on: bool) -> None:
        with self.lock:
            self._set_output(on)

    def status(self) -> dict:
        with self.lock:
            return {
                "room": self.room,
                "host": socket.gethostname(),
                "version": VERSION,
                "state": self.state,
                "channel": self.channel_id,
                "channel_name": self.channel["name"] if self.channel else None,
                "type": self.channel["type"] if self.channel else None,
                "output": "on" if self.output_on else "off",
                "output_actual": self.output_actual,
                "since": self.since,
                "retries": self.retries,
                "error": self.last_error,
                "uptime_s": int(time.monotonic() - self.started),
                "channels_source": self.channels.source,
                "channels_count": len(self.channels.all()),
                "audio_device": self.mpv.current_audio,
                "stream": self.stream_stats if self.state == "playing" and self.channel
                and self.channel["type"] == "stream" else None,
            }

    # ----- channel types ---------------------------------------------------- #

    def _play_web(self, ch: dict) -> None:
        self.sway.workspace(WS_WEB)
        self.mpv.stop()
        if not self.chromium.navigate(ch["url"]):
            self.last_error = "chromium failed to load page"
        self._set_output(True)
        self._set_state("playing")

    def _play_stream(self, ch: dict) -> None:
        self.sway.workspace(WS_WEB)
        self.chromium.navigate(self.holding_url(f"Connecting to {ch['name']}…"))
        self._set_output(True)
        self._set_state("connecting")
        self._start_mpv(ch)

    def _connect_timeout(self) -> float:
        ch = self.channel or {}
        return float(ch.get("connect_timeout", self.wd["connect_timeout"]))

    def _start_mpv(self, ch: dict) -> None:
        extra = []
        if "connect_timeout" in ch:   # on-demand feeds (hall/YouTube) take longer to appear
            extra.append(f"--network-timeout={int(float(ch['connect_timeout']))}")
        self.mpv.start(ch["url"], low_latency=bool(ch.get("low_latency", False)),
                       extra=extra + list(ch.get("mpv_args", [])))
        self._stream_started = time.monotonic()
        self._last_pos = None
        self._last_progress = time.monotonic()

    def _stream_failed(self, reason: str) -> None:
        log.warning("stream %s: %s", self.channel_id, reason)
        self.last_error = reason
        self.mpv.stop()
        self.sway.workspace(WS_WEB)
        name = self.channel["name"] if self.channel else "stream"
        msg = (self.channel or {}).get("offline_message") or f"{name} is unavailable — reconnecting…"
        self.chromium.navigate(self.holding_url(msg))
        self._set_state("reconnecting")
        backoff = min(2 ** self.retries, int(self.wd["max_backoff"]))
        self.retries += 1
        self._next_retry = time.monotonic() + backoff

    # ----- supervisor ------------------------------------------------------- #

    def tick(self) -> None:
        with self.lock:
            # Chromium must always be running (it is the idle/holding surface too)
            if not self.chromium.alive():
                log.warning("chromium not running - restarting")
                url = (self.channel["url"] if self.channel and self.channel["type"] == "web"
                       else self.chromium.current_url or self.preload_url())
                self.chromium.start(url)

            if self.channel and self.channel["type"] == "stream":
                self._tick_stream()

            self._reconcile_output()

        if self.channels.due():
            threading.Thread(target=self.channels.fetch, daemon=True).start()
        self._heartbeat()

    def _tick_stream(self) -> None:
        now = time.monotonic()
        if self.state == "reconnecting":
            if now >= self._next_retry:
                log.info("retrying stream %s (attempt %d)", self.channel_id, self.retries)
                self._start_mpv(self.channel)
                self._set_state("connecting")
            return

        if not self.mpv.alive():
            self._stream_failed("player exited")
            return

        pos = self.mpv.get("time-pos")
        vparams = self.mpv.get("video-params")
        has_media = vparams is not None or self.mpv.get("audio-params") is not None
        if pos is not None and pos != self._last_pos:
            self._last_pos = pos
            self._last_progress = now
            if self.state == "connecting" and has_media:
                self.sway.workspace(WS_VIDEO)
                self.retries = 0
                self.last_error = ""
                self._set_state("playing")
                self._stats_at = 0.0

        # playback stats for the trial (hardware decode in use? dropped frames?)
        if self.state == "playing" and now - getattr(self, "_stats_at", 0.0) >= 5:
            self._stats_at = now
            vp = vparams if isinstance(vparams, dict) else {}
            hw = self.mpv.get("hwdec-current")
            self.stream_stats = {
                "hwdec": hw if hw and hw != "no" else "none (software)",
                "resolution": f"{vp.get('w', '?')}x{vp.get('h', '?')}" if vp else None,
                "fps": self.mpv.get("estimated-vf-fps"),
                "dropped_frames": self.mpv.get("frame-drop-count"),
                "decoder_dropped_frames": self.mpv.get("decoder-frame-drop-count"),
            }

        if self.state == "connecting" and now - self._stream_started > self._connect_timeout():
            self._stream_failed("timed out connecting")
        elif self.state == "playing" and now - self._last_progress > float(self.wd["stall_seconds"]):
            self._stream_failed("stream stalled")

    def _heartbeat(self) -> None:
        hb = self.cfg["heartbeat"]
        if not hb["url"] or time.monotonic() - self._last_heartbeat < float(hb["seconds"]):
            return
        self._last_heartbeat = time.monotonic()
        body = json.dumps(self.status()).encode()

        def send():
            try:
                req = urllib.request.Request(hb["url"], data=body, method="POST",
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=3).close()
            except Exception as e:  # noqa: BLE001
                log.debug("heartbeat failed: %s", e)

        threading.Thread(target=send, daemon=True).start()

    def run_supervisor(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("supervisor tick failed")
            self._stop_evt.wait(1.0)

    def shutdown(self) -> None:
        self._stop_evt.set()
        with self.lock:
            self.mpv.stop()
            self.chromium.stop()


# --------------------------------------------------------------------------- #
# HTTP API
# --------------------------------------------------------------------------- #

HOLDING_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Roomcast</title>
<style>
html,body{{margin:0;height:100%;background:#0d0d0d;color:#eee;font-family:system-ui,'DejaVu Sans',sans-serif;cursor:none}}
.wrap{{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2vh}}
.msg{{font-size:4.5vh;font-weight:600}} .room{{font-size:2.2vh;color:#888;letter-spacing:.2em;text-transform:uppercase}}
.bar{{width:18vw;height:.6vh;background:#222;border-radius:1vh;overflow:hidden}}
.bar i{{display:block;width:35%;height:100%;background:#FE9C22;animation:s 1.4s ease-in-out infinite}}
@keyframes s{{0%{{transform:translateX(-100%)}}100%{{transform:translateX(300%)}}}}
</style></head><body><div class="wrap">{inner}<div class="room">{room}</div></div></body></html>"""

CONTROL_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Roomcast {room}</title><style>
body{{background:#111;color:#ddd;font-family:system-ui,sans-serif;max-width:640px;margin:2em auto;padding:0 1em}}
h1{{color:#FE9C22;font-size:1.4em}} button{{background:#222;color:#eee;border:1px solid #444;border-radius:6px;padding:.6em 1em;margin:.25em;cursor:pointer}}
button:hover{{border-color:#FE9C22}} .stop{{border-color:#c33}} pre{{background:#000;padding:1em;border-radius:6px;overflow:auto}}
input{{background:#000;color:#ddd;border:1px solid #444;padding:.4em;border-radius:4px;width:60%}}
</style></head><body><h1>Roomcast · {room}</h1>
<p>Token <input id="t" type="password" placeholder="API token"></p>
<div id="ch"></div><button class="stop" onclick="post('/stop',{{}})">Stop (output off)</button>
<pre id="s">…</pre>
<script>
const t=document.getElementById('t');try{{t.value=localStorage.getItem('rc_token')||''}}catch(e){{}}
t.onchange=()=>{{try{{localStorage.setItem('rc_token',t.value)}}catch(e){{}}}};
async function post(p,b){{const r=await fetch(p,{{method:'POST',headers:{{'Content-Type':'application/json','X-Roomcast-Token':t.value}},body:JSON.stringify(b)}});
document.getElementById('s').textContent=JSON.stringify(await r.json(),null,2);}}
async function load(){{const c=await (await fetch('/channels')).json();const d=document.getElementById('ch');d.innerHTML='';
for(const x of c.channels){{const b=document.createElement('button');b.textContent=x.name+' ('+x.type+')';b.onclick=()=>post('/play',{{channel:x.id}});d.appendChild(b);}}}}
async function poll(){{try{{document.getElementById('s').textContent=JSON.stringify(await (await fetch('/status')).json(),null,2)}}catch(e){{}}}}
load();poll();setInterval(poll,2000);
</script></body></html>"""


def make_handler(player: Player, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"roomcastd/{VERSION}"

        def log_message(self, fmt, *args):  # route through logging
            log.debug("%s %s", self.address_string(), fmt % args)

        # -- utils --
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _authed(self) -> bool:
            if not token:
                return True
            supplied = self.headers.get("X-Roomcast-Token", "")
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                supplied = auth[7:]
            return hmac.compare_digest(supplied.encode(), token.encode())

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length", "0") or 0)
            if n <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                return {}

        # -- routes --
        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            if u.path == "/status":
                return self._json(200, player.status())
            if u.path == "/health":
                return self._json(200, {"ok": True})
            if u.path == "/channels":
                chans = [{"id": k, "name": v["name"], "type": v["type"]} for k, v in player.channels.all().items()]
                return self._json(200, {"channels": chans, "source": player.channels.source})
            if u.path == "/holding":
                msg = q.get("msg", [""])[0]
                room = q.get("room", [player.room])[0]
                inner = (f'<div class="msg">{html.escape(msg)}</div><div class="bar"><i></i></div>' if msg else "")
                return self._send(200, HOLDING_HTML.format(inner=inner, room=html.escape(room)).encode(),
                                  "text/html; charset=utf-8")
            if u.path == "/":
                return self._send(200, CONTROL_HTML.format(room=html.escape(player.room)).encode(),
                                  "text/html; charset=utf-8")
            return self._json(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            u = urllib.parse.urlparse(self.path)
            if not self._authed():
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "bad or missing token"})
            body = self._body()
            q = urllib.parse.parse_qs(u.query)
            if u.path == "/play":
                if body.get("url"):
                    ok, msg = player.play(adhoc=body)
                else:
                    cid = body.get("channel") or q.get("channel", [None])[0]
                    ok, msg = player.play(cid)
                return self._json(200 if ok else 404, {"ok": ok, "message": msg, "status": player.status()})
            if u.path == "/stop":
                player.stop()
                return self._json(200, {"ok": True, "status": player.status()})
            if u.path == "/reload-channels":
                ok = player.channels.fetch()
                return self._json(200, {"ok": ok, "count": len(player.channels.all())})
            if u.path == "/output":
                player.force_output(bool(body.get("on", False)))
                return self._json(200, {"ok": True, "status": player.status()})
            return self._json(404, {"error": "not found"})

    return Handler


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser(description="Roomcast classroom player daemon")
    ap.add_argument("--config", default="/etc/roomcast/config.toml")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    token = str(cfg["api"]["token"])
    if not token:
        log.warning("API token is empty - anyone on the network can control this player")

    player = Player(cfg)
    server = ThreadingHTTPServer((cfg["api"]["bind"], int(cfg["api"]["port"])), make_handler(player, token))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("roomcastd %s for room %s listening on %s:%s", VERSION, player.room,
             cfg["api"]["bind"], cfg["api"]["port"])

    player.boot()

    def _exit(signum, _frame):
        log.info("signal %s - shutting down", signum)
        player.shutdown()
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _exit)
    signal.signal(signal.SIGINT, _exit)
    player.run_supervisor()
    return 0


if __name__ == "__main__":
    sys.exit(main())
