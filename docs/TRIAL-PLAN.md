# Trial plan: Raspberry Pi 4 vs Dell Latitude 5340

Goal: decide which player hardware to roll out to 55 rooms. Both units run the identical Roomcast build,
so the hardware is the only variable.

## Setup
- Media server with the test pattern running (`rtsp://media:8554/test`, 1080p30, clock burned in)
- Both players installed per DEPLOYMENT.md, each in a real classroom with an Epson projector, and the auto-switcher
  between player + wall HDMI and the projector's HDMI input
- Q-SYS plugin with both rooms configured and wired
- A phone showing network time (for latency photos), and a laptop with HDMI and Miracast

## Tests

| # | Test | How | Pass when | Pi 4 | 5340 |
|---|---|---|---|---|---|
| 1 | **Idle = no signal** | Boot, leave idle | Epson reports **No Signal**; with Auto Source Search on, it keeps searching | | |
| 2 | **Miracast while idle** | Teacher connects Miracast with the player idle | Projector switches to mirroring without pressing Source Search | | |
| 3 | **HDMI laptop while idle** | Plug laptop into wall HDMI | Switcher + projector show the laptop automatically | | |
| 4 | **Exam clock on request** | Panel/Q-SYS: Play examclock | Clock visible in **≤ 2 s**; projector switched input automatically | | |
| 5 | **Laptop takes over / falls back** | With exam clock showing, plug the laptop in, then unplug | Laptop takes over; on unplug, clock returns (check the switcher's priority behaviour) | | |
| 6 | **Stream start** | Play test | Picture in **≤ 5 s**, holding slide shown while connecting | | |
| 7 | **Decode load** | `roomcastctl status` during test pattern for 60 min; Pi: `vcgencmd measure_temp`; laptop: `sudo intel_gpu_top` / `top` | `hwdec` ≠ software; dropped frames ≈ 0; CPU < 30 %; Pi < 70 °C | | |
| 8 | **Latency** | Photograph the projector next to the phone clock; compare with the burned-in time | Record: normal vs `test-lowlatency` channel | | |
| 9 | **Audio** | Test pattern 1 kHz tone | Tone from the projector speakers, not the laptop speakers | | |
| 10 | **Stream loss** | Stop MediaMTX for 30 s, then start it | Holding slide "unavailable — reconnecting", recovers by itself | | |
| 11 | **Projector off clears** | Exam clock on, power projector off via panel, power on | Room comes back idle (No Signal); Q-SYS shows Idle | | |
| 12 | **Power cut** | Kill power mid-stream, restore | Boots to idle unattended; no dialogs; Pi SD card still fine after 10 cycles | | |
| 13 | **Projector off at boot** | Projector off, reboot player, power projector on, Play | Picture appears (Pi: test with and without `--pi-force-hdmi`) | | |
| 14 | **Soak** | Script: play/stop every 2 min for 24 h (below) | No crashes, memory stable (`free -m` before/after), `retries` stays 0 | | |
| 15 | **Broadcast** | Q-SYS Send to all → hall/test, then Stop all | Both rooms within a few seconds of each other | | |
| 16 | **Bandwidth** | MediaMTX API / switch port stats during test 7 | ~4–5 Mbps per player | | |

Soak script (run from your PC):
```bash
for i in $(seq 1 720); do
  for h in rc-pi4 rc-5340; do roomcastctl -H $h -t "$TOKEN" play $([ $((i%2)) = 0 ] && echo test || echo examclock) >/dev/null; done
  sleep 60
  for h in rc-pi4 rc-5340; do roomcastctl -H $h -t "$TOKEN" stop >/dev/null; done
  sleep 60
done
```

## Decision guide
- **Pi 4 passes everything** → cheapest roll-out. Budget for official PSUs, cases with heatsinks, high-endurance SD cards
  and the read-only overlay.
- **Pi 4 fails 7 or 14** (thermal, dropped frames, Chromium instability) → x86. Price the ex-lease
  Wyse 5070 against OptiPlex Micro. Both use the same Debian build as the 5340.
- **Fails 1 on either** → the HDMI/DP output is not actually dropping the signal. Try a different adapter or cable,
  or on the Pi drop `--pi-force-hdmi`, before blaming the design.
- Record auto-switcher behaviour in test 5. The fallback behaviour decides which switcher model to buy for 55 rooms.
