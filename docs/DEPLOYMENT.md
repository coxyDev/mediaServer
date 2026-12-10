# Roomcast deployment

Order: **1. network → 2. media server → 3. channel list → 4. players → 5. Q-SYS → 6. hall encoder.**
For the trial you can skip the hall encoder and use the built-in test pattern.

---

## 1. Network

| From | To | Port | Purpose |
|---|---|---|---|
| Q-SYS Core | each player | TCP 8080 | Roomcast API |
| players | media server | TCP 8554 | RTSP streams |
| players | webserver | TCP 80/443 | exam clock pages, `channels.json` |
| Q-SYS Core | webserver | TCP 80/443 | `channels.json` (plugin channel list) |
| hall encoder | media server | UDP 8890 (SRT) or TCP 1935 (RTMP) | hall feed ingest |
| admin PCs | media server | TCP 8888 / 8889 (+UDP 8189) | HLS / WebRTC preview in a browser |
| admin PCs | players | TCP 22 | SSH |

- Give players **DHCP reservations and DNS names** (e.g. `rc-b12.stmc.local`). The Q-SYS plugin accepts either.
- All streaming is **unicast**, so it crosses VLANs normally and needs no multicast/IGMP/PIM changes on the
  BCE-managed network. Budget **4–6 Mbps per room** watching a stream (55 rooms ≈ 300 Mbps out of the media server).
  Check the uplinks of the classroom block switches before a whole-school broadcast.
- Players must be **wired**. On the Latitude 5340 use a USB-C gigabit adapter.
- Optional hardening: restrict port 8080 on each player to the Q-SYS Core (and your PC) with nftables:
  ```
  sudo apt install nftables
  sudo tee /etc/nftables.conf >/dev/null <<'EOF'
  table inet filter {
    chain input {
      type filter hook input priority 0; policy accept;
      tcp dport 8080 ip saddr != { 10.0.0.10, 10.0.0.20 } drop   # Core, admin PC - edit
    }
  }
  EOF
  sudo systemctl enable --now nftables
  ```

---

## 2. Media server (MediaMTX)

A small Debian/Ubuntu VM (2 vCPU, 2 GB RAM, a static IP or DNS name such as `media.stmc.local`).

```bash
scp -r roomcast/server you@media:
ssh you@media
sudo ~/server/install-server.sh --publish-password 'choose-an-encoder-password'
```

This installs MediaMTX as a service, a **1080p30 test pattern with an on-screen clock** at
`rtsp://media:8554/test` (for latency checks), and a restream service.

Check it: open `http://media:8889/test/` in a browser (WebRTC preview), or
`mpv rtsp://media:8554/test` from any PC.

**YouTube live (on demand):** the server pulls the stream once, and only while at least one room is
watching, so 55 rooms don't each pull it from the internet. Point it at your channel's **/live** URL, which
always resolves to whatever is live right now:
```bash
sudoedit /etc/roomcast-restream/youtube.env     # SOURCE_URL="https://www.youtube.com/@YourHandle/live"
```
That's all. When a room picks **Live Stream**, MediaMTX runs `restream.sh youtube`. If the channel isn't live yet,
rooms show "Waiting for the live stream to start…" and retry, so the picture appears by itself once you go live.
60 s after the last room leaves, the pull stops. Watch it with `journalctl -u mediamtx -f`.
Expect YouTube's normal delay (roughly 10–30 s behind the room).
streamlink is installed in its own venv. Update it each term, because YouTube changes break old versions:
`sudo /opt/roomcast-server/venv/bin/pip install -U streamlink`.
Only restream content the school has the right to redistribute internally.

---

## 3. Channel list

Copy `server/channels.example.json` to the internal webserver, e.g. `http://webserver.stmc.local/roomcast/channels.json`.

```json
{ "channels": {
    "examclock": { "name": "Exam Clock", "type": "web",    "url": "http://webserver.stmc.local/examclock/" },
    "hall":      { "name": "Main Hall",  "type": "stream", "url": "rtsp://media.stmc.local:8554/hall" }
} }
```

- `type`: `web` (Chromium) or `stream` (mpv, anything mpv/ffmpeg can open)
- optional `low_latency: true` (mpv low-latency profile: about 0.5 s instead of 1–2 s, but less tolerant of network jitter)
- optional `mpv_args: ["--…"]` for per-channel mpv options

Players re-fetch this every 5 minutes and keep a cached copy, so they still work if the webserver is down
at boot. Q-SYS reads the same file to fill the channel drop-downs. To add a channel, edit this one file.

---

## 4. Players

### 4a. Base OS

| Device | OS image |
|---|---|
| Raspberry Pi 4 | **Raspberry Pi OS Lite (64-bit)**. Use Imager to preset hostname, SSH key and user |
| Latitude 5340 / Wyse 5070 / OptiPlex | **Debian 13 netinst**: deselect every desktop and select *SSH server* + *standard system utilities* only |

Latitude BIOS (F2) before installing:
- **Battery Settings → Custom** charge, start 50 / stop 60 % (or "Primarily AC use"), so a laptop that's always plugged in doesn't swell
- **Power Management → AC Behavior → Wake on AC** (power on when power returns)
- **Lid Switch:** disable "Power On Lid Open"; check it boots with the lid shut
- **Camera** and **Microphone** disabled under Integrated Devices
- **Secure Boot** can stay on (Debian's signed shim works)

Wyse 5070: clear or record any BIOS password left by the previous owner, and set **AC Recovery → Power On**.

### 4b. Install

```bash
scp -r roomcast/player you@rc-b12:
ssh you@rc-b12
sudo ~/player/install.sh \
  --room "B12" \
  --token 'same-long-random-token-as-in-qsys' \
  --channels-url http://webserver.stmc.local/roomcast/channels.json \
  --hostname rc-b12
sudo reboot
```

**Site file, so you don't type the token on every unit.** Put the shared settings on the media VM once:
```bash
# on the media VM
sudo install -d -m 755 /etc/roomcast
sudo tee /etc/roomcast/site.env >/dev/null <<'EOF2'
TOKEN=<the token Q-SYS uses>
CHANNELS_URL=http://helpdesk.stmc.qld.edu.au/roomcast/channels.json
EOF2
sudo chown stmcadmin /etc/roomcast/site.env && sudo chmod 600 /etc/roomcast/site.env
```
then each player is just:
```bash
sudo bash ~/mediaServer/player/install.sh --site stmcadmin@10.239.109.193:/etc/roomcast/site.env \
  --room R101 --hostname rc-r101
```
The installer copies the file over SSH as you (it prompts for the VM password unless you use SSH keys). The file
is only parsed for `TOKEN`, `CHANNELS_URL`, `PRELOAD` and `AUDIO`, never run. `--site` also takes an
`https://` URL (only if Apache restricts that file to admin IPs) or a local path, and a `site.env` placed next to
`install.sh` (e.g. on a USB stick) is picked up automatically. Keep `site.env` out of Git; it's in `.gitignore`.

Pi 4 extras:
- Hardware decode: the installer sets `hwdec = "v4l2m2m-copy"`, because mpv's `auto-safe` setting never picks the Pi's
  V4L2 decoder. Check with `roomcastctl status` while a stream plays: `stream.hwdec` should read `v4l2m2m-copy`.
- `--pi-force-hdmi` keeps HDMI enabled even if the projector was off at boot. **Test with and without it**
  (trial test 1): forcing the mode must still give "No Signal" when idle.
- Audio: HDMI0 is used automatically.
- When the configuration is final, make the SD card read-only: `sudo raspi-config nonint do_overlayfs 0 && sudo reboot`
  (run it again with `1` to make changes). Use high-endurance cards regardless.

**Audio** is automatic: with `audio_device = "hdmi"` (the default) the player checks which HDMI/DP port has a
display connected each time a stream starts, and sends sound there. `roomcastctl status` shows the device it chose
under `audio_device`. On Intel laptops the installer also adds `firmware-sof-signed`, which needs Debian's
*non-free-firmware* component (enabled by default on Debian 12+ installs). If `aplay -l` lists no cards, enable it.

What the installer does: installs sway, Chromium, mpv (plus VA-API drivers and audio firmware on Intel); creates a locked `roomcast` user
that autologins on tty1 and starts sway; sway starts `roomcastd` as a systemd user service (restarted if it
exits); disables suspend and lid actions. The display output is **off** after boot.

### 4c. Check it

```bash
roomcastctl status                    # on the player (token read from config)
roomcastctl play test                 # test pattern should appear within a few seconds
roomcastctl status                    # "stream": {"hwdec": "vaapi" / "v4l2m2m" ...} - must not be "none (software)"
roomcastctl play examclock
roomcastctl stop                      # projector should report No Signal
```
Or open `http://rc-b12:8080/` for the bench control page.

Logs: `sudo journalctl _UID=$(id -u roomcast) -f`. Sway's own log: `/home/roomcast/sway.log`.
Restart the daemon: `sudo systemctl --user -M roomcast@ restart roomcast`.

### 4d. Cloning to 55 rooms

Build one reference player, run the trial, then image it (Clonezilla, or FOG for PXE imaging). After imaging each unit:
```bash
sudo hostnamectl set-hostname rc-c14
sudo sed -i 's/^name = .*/name = "C14"/' /etc/roomcast/config.toml
sudo rm -f /etc/machine-id && sudo systemd-machine-id-setup     # unique DHCP identity
sudo reboot
```
Or re-run `install.sh --room C14 --force-config …`, which is idempotent.

---

## 5. Q-SYS

1. Copy `qsys/roomcast.qplug` to `Documents\QSC\Q-Sys Designer\Plugins\` and restart Designer.
   It appears under **Plugins → STMC → Roomcast Controller**.
2. Properties: **Room Count** (one plugin can drive all 55, or use one per building), **Poll Interval**, **Player Port** (8080).
3. In the plugin: set **Channels URL** (same `channels.json`) and **Token**.
4. **Rooms and projectors, no wiring needed (v0.3):**
   - Plugin **Properties**:
     - **Projector Prefix**: `Proj_` (the start of every Epson component's Code Name).
     - **Epson HDMI Input**: the Epson plugin control that selects the HDMI input the auto-switcher feeds. Either a
       button name (e.g. `InputHDMI1`) or `ControlName=value` for a combo box (e.g. `Input=HDMI1`).
     - **Epson Wireless Input**: the same for Screen Mirroring (e.g. `Input=Screen Mirroring`).
     - **Epson Power Status**: the power status control. When a projector turns off, that room's content stops.
     - **Player Host Pattern** (optional): e.g. `rc-{room}.stmc.local`, used when a room's Host is blank.
     The exact Epson control names are the ones your touch panel prints to Serial on first run (`CTL_*` defines).
   - Press **Discover rooms**: every empty row is filled with a room found from the `Proj_*` components
     (`Proj_R101` → `R101`). Clear any you don't want, e.g. M8.
   - Fill in **Host** for rooms that have a player (or use the host pattern). Rooms without a player just show Offline.
   - Every Epson component needs **Script Access = All**, so the plugin (script) and the panels (external) can both reach it.
   - The old per-room pins (Select Projector Input, Select Wireless Input, Projector Power) still work if you'd rather wire.
5. **Touch panel / UCI:** expose each room's **Channel**, **Play** and **Stop** as Named Controls (or UCI buttons).
   **Channel** accepts the display name ("Exam Clock") *or* the channel id ("examclock"), so an ESP32 panel
   button can set `Channel = examclock` and pulse `Play`.
6. **Broadcast:** choose **Broadcast Channel**, then press **Send to all** to play it in every configured room.
   **Stop all** returns every room to idle. Wire these to a scheduler (e.g. your bell scheduler logic)
   for exam blocks.

### Classroom touch panels (Source button)

Panel firmware v2.2 and later replaces **Source Search** with **Source** (Laptop (HDMI) / Wireless display / school channels).
1. Set the plugin's **Code Name** to `Roomcast` and **Script Access** to *External* (or *All*).
2. Each room's **Name** must match the panel's room label: the Epson component Code Name minus `Proj_`
   (e.g. `Proj_R101` → `R101`). Case, spaces, `_` and `-` are ignored.
3. Set **Epson Wireless Input** in the plugin properties (see step 4 above). No wiring needed.
4. Rooms with no matching row (e.g. the M8 theatre) keep plain Source Search automatically.

Panel ↔ plugin interface (QRC, per room): write `Source [N]` = `hdmi` | `wireless` | `off` | channel id; read
`CurrentSource [N]`, `State [N]`, and the global `ChannelList` (JSON). `Source` resets itself to empty after each
command, so choosing the same source twice still works.

Status: green **Online** = the player answered its last poll, orange **Active** = content requested. Plugin
**Status** shows a fault if the channel list can't be fetched, and "compromised" if any player is offline.

---

## 6. Hall feed

### 6a. OBS on the hall PC, started on demand (current setup)

ATEM Mini Extreme → USB-C → OBS on the hall PC → media server. OBS is started and stopped remotely: the first room
that picks **Main Hall** makes the server tell OBS to start sending, and 60 s after the last room leaves it's told to stop.
OBS just needs to be **open** with the ATEM scene loaded during events.

1. OBS: **Tools → WebSocket Server Settings**: enable, port 4455, set a password. Allow TCP 4455 from the media server
   through the hall PC's firewall.
2. Media server: `sudoedit /etc/roomcast-restream/obs-hall.env` and set `OBS_HOST`, `OBS_PASSWORD` and `OBS_OUTPUT`:
   - `OBS_OUTPUT=stream`: OBS's **Stream** output goes to the media server (Settings → Stream: Custom,
     `rtmp://media:1935`, key `hall?user=publisher&pass=<password>`). Use this if OBS doesn't also stream to YouTube.
   - `OBS_OUTPUT=record`: if OBS's Stream button is used for **YouTube**, send the classroom feed through the
     **Recording** output instead. Settings → Output → Recording → Type **Custom Output (FFmpeg)**, FFmpeg output type
     **Output to URL**: `rtmp://media:1935/hall?user=publisher&pass=<password>`, container **flv**, video H.264
     (hardware or libx264) 4500 kbps with a 1 s keyframe interval, audio AAC 128 kbps. Recording is then the classroom
     feed and Streaming stays free for YouTube. Record locally on the ATEM's USB disk if you need a recording.
3. If someone starts the output by hand, the server leaves it running when rooms go away. It only stops what it started.

OBS encoder settings: CBR 4500 kbps, keyframe interval 1 s, B-frames 0, 1920×1080 at 25 (or 30) fps to match the ATEM,
AAC 128 kbps, 48 kHz, Rec. 709 / Limited range.

### 6b. Dedicated hardware encoder (alternative)


Put one Blustream **IP250UHD-RX** in the rack as the "broadcast feed" and route the hall source to it via the
ACM210 (which Q-SYS already controls). Its HDMI output goes into a standalone HDMI→H.264 encoder with SRT or RTMP output.

Encoder settings:
| Setting | Value |
|---|---|
| Video | H.264 High, 1920×1080, 25 or 30 fps (drop 50/60 → 25/30) |
| Bitrate | CBR 4–6 Mbps |
| GOP / keyframe interval | **1 second** (= frame rate). Rooms join and recover quickly |
| B-frames | 0 (lower latency) |
| Audio | AAC-LC, 48 kHz stereo, 128 kbps |
| Output | SRT caller → `srt://media.stmc.local:8890?streamid=publish:hall:publisher:<password>&latency=200000` |
| or | RTMP → `rtmp://media.stmc.local:1935/hall?user=publisher&pass=<password>` |

**HDCP:** copy-protected sources (Apple TV, streaming apps) will be black at the encoder. That's expected.

---

## Troubleshooting

| Symptom | Check |
|---|---|
| Projector still shows a signal when idle | `roomcastctl status` → `output_actual` should be `off`. If it's off and the projector still sees a signal, the DP adapter or a forced mode is holding the link up |
| Content requested, screen stays dark | `output_actual: absent` = no display detected (cable, switcher). Check the projector input |
| Hall: "Waiting for the Main Hall feed…" forever | OBS not open, WebSocket off/wrong password, or 4455 blocked: `journalctl -u mediamtx -n 30` shows the obs-control lines |
| Live Stream: always "Waiting…" | Channel not live, wrong `SOURCE_URL`, or the VM can't reach youtube.com: run `sudo -u mediamtx /opt/roomcast-server/restream.sh youtube` to see streamlink's error |
| Stuck on "Connecting…" | `mpv rtsp://media:8554/<path>` from a PC; on the server: `curl -s 127.0.0.1:9997/v3/paths/list` |
| Choppy video | `status.stream.hwdec`: if it says "none (software)", the VA-API/V4L2 driver is missing |
| Q-SYS shows "Rejected: check API token" | Plugin token ≠ `/etc/roomcast/config.toml` token |
| Q-SYS channel list empty | Channels URL not reachable from the Core (VLAN/firewall), or JSON error: `curl` it |
