"""HDMI audio detection against fake /proc/asound trees and amixer output.  Run: python3 tests/test_hdmi_audio.py"""
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "player"))
import roomcastd  # noqa: E402

CONTROLS = """numid=2,iface=CARD,name='Headphone Jack'
numid=17,iface=CARD,name='HDMI/DP,pcm=3 Jack'
numid=23,iface=CARD,name='HDMI/DP,pcm=7 Jack'
numid=29,iface=CARD,name='HDMI/DP,pcm=8 Jack'
numid=10,iface=MIXER,name='Master Playback Volume'
"""


def cget(on: bool) -> str:
    return ("numid=x,iface=CARD,name='HDMI/DP,pcm=? Jack'\n"
            "  ; type=BOOLEAN,access=r-------,values=1\n"
            f"  : values={'on' if on else 'off'}\n")


def fake_run(connected_numid):
    def run(cmd, **kw):
        if cmd[3] == "controls":
            return types.SimpleNamespace(stdout=CONTROLS)
        numid = cmd[4].split("=")[1]
        return types.SimpleNamespace(stdout=cget(numid == connected_numid))
    return run


def tree(*ids):
    d = Path(tempfile.mkdtemp())
    for i, cid in enumerate(ids):
        (d / f"card{i}").mkdir()
        (d / f"card{i}" / "id").write_text(cid + "\n")
    return d


# Intel laptop, display on the second HDMI/DP pin (pcm 7)
assert roomcastd.detect_hdmi_audio(fake_run("23"), tree("PCH")) == "alsa/plughw:CARD=PCH,DEV=7"
# SOF card name
assert roomcastd.detect_hdmi_audio(fake_run("17"), tree("sofhdadsp")) == "alsa/plughw:CARD=sofhdadsp,DEV=3"
# nothing connected -> None (mpv default)
assert roomcastd.detect_hdmi_audio(fake_run("none"), tree("PCH")) is None
# Raspberry Pi
assert roomcastd.detect_hdmi_audio(fake_run("none"), tree("Headphones", "vc4hdmi0", "vc4hdmi1")) \
    == "alsa/hdmi:CARD=vc4hdmi0,DEV=0"
# no sound cards at all
assert roomcastd.detect_hdmi_audio(fake_run("none"), tree()) is None
# amixer missing
def boom(*a, **k): raise FileNotFoundError("amixer")
assert roomcastd.detect_hdmi_audio(boom, tree("PCH")) is None

# mpv argument wiring
m = roomcastd.Mpv(roomcastd.deep_merge(roomcastd.DEFAULTS, {"mpv": {"binary": "true"}}), Path("/tmp"))
roomcastd.detect_hdmi_audio = lambda: "alsa/plughw:CARD=PCH,DEV=7"
m.start("rtsp://x/test"); m.stop()
assert m.current_audio == "alsa/plughw:CARD=PCH,DEV=7"
roomcastd.detect_hdmi_audio = lambda: None
m.start("rtsp://x/test"); m.stop()
assert m.current_audio == "auto"
print("hdmi audio tests: all passed")
