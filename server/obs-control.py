#!/usr/bin/env python3
"""
obs-control.py - start an OBS output when a classroom asks for a feed, stop it when nobody is watching.

MediaMTX runs this as `runOnDemand` for a path (e.g. `hall`):
  * first viewer arrives  -> MediaMTX starts this script -> OBS starts sending to the media server
  * last viewer leaves    -> after runOnDemandCloseAfter MediaMTX stops this script -> OBS output stops

Usage:  obs-control.py /etc/roomcast-restream/obs-hall.env

Env file:
  OBS_HOST=10.x.x.x        hall PC running OBS (WebSocket server enabled)
  OBS_PORT=4455
  OBS_PASSWORD=...         Tools > WebSocket Server Settings in OBS
  OBS_OUTPUT=stream        "stream" = OBS's Stream button sends to the media server
                           "record" = OBS's Recording output (Custom FFmpeg -> URL) sends to the media server,
                                      leaving the Stream button free for YouTube

If the output was already running when we were started (an operator pressed it by hand),
we leave it running when viewers go away.
"""
from __future__ import annotations

import logging
import signal
import sys
import threading
from pathlib import Path

import obsws_python as obs

log = logging.getLogger("obs-control")
CHECK_SECONDS = 5


def read_env(path: str) -> dict:
    env = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class ObsOutput:
    def __init__(self, client, kind: str):
        self.c = client
        self.kind = kind

    def active(self) -> bool:
        st = self.c.get_stream_status() if self.kind == "stream" else self.c.get_record_status()
        return bool(st.output_active)

    def start(self) -> None:
        (self.c.start_stream if self.kind == "stream" else self.c.start_record)()

    def stop(self) -> None:
        (self.c.stop_stream if self.kind == "stream" else self.c.stop_record)()


def run(env: dict, stop_evt: threading.Event, client_factory=obs.ReqClient) -> int:
    kind = env.get("OBS_OUTPUT", "stream").lower()
    if kind not in ("stream", "record"):
        log.error("OBS_OUTPUT must be 'stream' or 'record'")
        return 2
    try:
        client = client_factory(host=env.get("OBS_HOST", "localhost"), port=int(env.get("OBS_PORT", "4455")),
                                password=env.get("OBS_PASSWORD", ""), timeout=5)
    except Exception as e:  # noqa: BLE001
        log.error("cannot reach OBS at %s:%s - %s", env.get("OBS_HOST"), env.get("OBS_PORT", "4455"), e)
        return 1

    out = ObsOutput(client, kind)
    started_by_us = False
    try:
        if out.active():
            log.info("OBS %s output already running - leaving it as the operator set it", kind)
        else:
            log.info("viewer requested feed - starting OBS %s output", kind)
            out.start()
            started_by_us = True

        # Stay alive while viewers want the feed. If OBS's output stops underneath us (crash,
        # someone clicked stop) restart it, but only if we were the ones who started it.
        while not stop_evt.wait(CHECK_SECONDS):
            try:
                if started_by_us and not out.active():
                    log.warning("OBS %s output stopped unexpectedly - restarting", kind)
                    out.start()
            except Exception as e:  # noqa: BLE001
                log.warning("OBS check failed: %s", e)
    finally:
        if started_by_us:
            try:
                log.info("no viewers left - stopping OBS %s output", kind)
                out.stop()
            except Exception as e:  # noqa: BLE001
                log.warning("could not stop OBS output: %s", e)
        try:
            client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s obs-control %(levelname)s %(message)s")
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    env = read_env(sys.argv[1])
    stop_evt = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop_evt.set())
    return run(env, stop_evt)


if __name__ == "__main__":
    sys.exit(main())
