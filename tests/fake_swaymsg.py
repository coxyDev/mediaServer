#!/usr/bin/env python3
"""Stand-in for swaymsg used by the test harness. Keeps output state in a JSON file."""
import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ.get("FAKE_SWAY_STATE", "/tmp/fake_sway.json"))
LOG = Path(os.environ.get("FAKE_SWAY_LOG", "/tmp/fake_sway.log"))
LEGACY = os.environ.get("FAKE_SWAY_LEGACY") == "1"   # emulate sway 1.7 (dpms only)


def load():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"outputs": [
        {"name": "eDP-1", "active": True, "power": True, "dpms": True},
        {"name": "HDMI-A-1", "active": True, "power": True, "dpms": True},
    ], "workspace": "1"}


s = load()
args = sys.argv[1:]
with LOG.open("a") as f:
    f.write(" ".join(args) + "\n")

if args[:2] == ["-t", "get_outputs"]:
    outs = s["outputs"]
    if LEGACY:
        outs = [{k: v for k, v in o.items() if k != "power"} for o in outs]
    print(json.dumps(outs))
    sys.exit(0)

cmd = " ".join(args).split()
ok = True
if cmd[:1] == ["output"] and len(cmd) >= 3:
    name, verb = cmd[1], cmd[2]
    o = next((x for x in s["outputs"] if x["name"] == name), None)
    if o is None:
        ok = False
    elif verb == "disable":
        o["active"] = False
    elif verb in ("power", "dpms"):
        if verb == "power" and LEGACY:
            ok = False
        else:
            o["power"] = o["dpms"] = cmd[3] == "on"
    else:
        ok = False
elif cmd[:2] == ["workspace", "number"]:
    s["workspace"] = cmd[2]
STATE.write_text(json.dumps(s))
print(json.dumps([{"success": ok}]))
sys.exit(0 if ok else 2)
