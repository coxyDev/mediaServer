"""Tests for server/obs-control.py with a fake OBS client.  Run: python3 tests/test_obs_control.py"""
import importlib.util
import sys
import threading
import time
import types
from pathlib import Path

# obs-control imports obsws_python at module level; provide a stub if it isn't installed
if "obsws_python" not in sys.modules:
    try:
        import obsws_python  # noqa: F401
    except ImportError:
        sys.modules["obsws_python"] = types.SimpleNamespace(ReqClient=None)

spec = importlib.util.spec_from_file_location("obs_control", Path(__file__).parent.parent / "server" / "obs-control.py")
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)
oc.CHECK_SECONDS = 0.05


class FakeObs:
    def __init__(self, active=False, **kw):
        self.kw = kw
        self.stream = active
        self.record = False
        self.calls = []

    def _st(self, v):
        return types.SimpleNamespace(output_active=v)

    def get_stream_status(self): return self._st(self.stream)
    def get_record_status(self): return self._st(self.record)
    def start_stream(self): self.calls.append("start_stream"); self.stream = True
    def stop_stream(self): self.calls.append("stop_stream"); self.stream = False
    def start_record(self): self.calls.append("start_record"); self.record = True
    def stop_record(self): self.calls.append("stop_record"); self.record = False
    def disconnect(self): self.calls.append("disconnect")


def run_for(env, fake, seconds=0.3, mid=None):
    ev = threading.Event()
    t = threading.Thread(target=lambda: setattr(run_for, "rc", oc.run(env, ev, client_factory=lambda **kw: fake)))
    t.start()
    time.sleep(seconds / 2)
    if mid:
        mid()
    time.sleep(seconds / 2)
    ev.set()
    t.join(2)
    return run_for.rc


# 1. normal: start on demand, stop when viewers leave
f = FakeObs()
assert run_for({"OBS_OUTPUT": "stream"}, f) == 0
assert f.calls[:1] == ["start_stream"] and "stop_stream" in f.calls, f.calls

# 2. operator already streaming: never stop it
f = FakeObs(active=True)
run_for({"OBS_OUTPUT": "stream"}, f)
assert "start_stream" not in f.calls and "stop_stream" not in f.calls, f.calls

# 3. record mode uses the recording output
f = FakeObs()
run_for({"OBS_OUTPUT": "record"}, f)
assert f.calls[0] == "start_record" and "stop_record" in f.calls and "start_stream" not in f.calls, f.calls

# 4. output dies mid-way -> restarted
f = FakeObs()
run_for({"OBS_OUTPUT": "stream"}, f, mid=lambda: setattr(f, "stream", False))
assert f.calls.count("start_stream") >= 2, f.calls

# 5. OBS unreachable -> non-zero exit, no crash
def boom(**kw): raise ConnectionRefusedError("refused")
assert oc.run({"OBS_HOST": "x"}, threading.Event(), client_factory=boom) == 1

# 6. bad output kind
assert oc.run({"OBS_OUTPUT": "nope"}, threading.Event(), client_factory=lambda **kw: FakeObs()) == 2

# 7. env parsing
p = Path("/tmp/obs-test.env")
p.write_text('# c\nOBS_HOST="10.1.2.3"\nOBS_PASSWORD=pa=ss\n\nOBS_OUTPUT=record\n')
e = oc.read_env(str(p))
assert e == {"OBS_HOST": "10.1.2.3", "OBS_PASSWORD": "pa=ss", "OBS_OUTPUT": "record"}, e

print("obs-control tests: all passed")
