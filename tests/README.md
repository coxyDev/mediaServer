# Development tests

No projector needed. These run on any Linux box with python3, mpv, Chrome/Chromium and lua5.4.

**Q-SYS plugin logic** (mocked Controls, HttpClient, Timer, rapidjson):
```bash
lua5.4 tests/qplug_mock_test.lua qsys/roomcast.qplug
```

**Player daemon without a display.** `fake_swaymsg.py` stands in for sway and records output power and
workspace changes in `/tmp/fake_sway.json`. Example config overrides:
```toml
[chromium]
extra_args = ["--headless=new"]
ozone_platform = ""
[mpv]
extra_args = ["--vo=null", "--ao=null"]
[sway]
swaymsg = "/path/to/tests/fake_swaymsg.py"
```
Set `FAKE_SWAY_LEGACY=1` to emulate sway 1.7 (`dpms` instead of `power`), as on Debian 12 / Pi OS Bookworm.
