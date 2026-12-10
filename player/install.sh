#!/usr/bin/env bash
# Roomcast player installer.
#
# Supported: Debian 12/13 (x86 laptops, Wyse 5070, OptiPlex Micro) and
#            Raspberry Pi OS Lite 64-bit (Bookworm or later) on a Pi 4.
# Start from a minimal install (no desktop environment) with SSH enabled, then:
#
#   sudo ./install.sh --room B12 --token 'long-random-string' \
#        --channels-url http://webserver.stmc.local/roomcast/channels.json
#
# Options:
#   --room NAME           room label (required)
#   --site SOURCE         load TOKEN and CHANNELS_URL from a site file instead of typing them:
#                           stmcadmin@10.239.109.193:/etc/roomcast/site.env   (scp - recommended)
#                           https://webserver/roomcast/site.env               (restrict it in Apache!)
#                           /path/to/site.env                                 (local file / USB)
#                         A site.env next to this script is loaded automatically.
#                         Env vars ROOMCAST_TOKEN / ROOMCAST_CHANNELS_URL also work.
#   --token TOKEN         API token Q-SYS will send (overrides the site file)
#   --channels-url URL    central channels.json (overrides the site file)
#   --preload ID          web channel to keep loaded while idle   (default: examclock)
#   --audio DEVICE        "hdmi" (default) = find the connected HDMI/DP port automatically at playback,
#                         "auto" = mpv's default device, or a fixed mpv device e.g. alsa/plughw:CARD=PCH,DEV=3
#   --hostname NAME       also set the system hostname (e.g. rc-b12)
#   --pi-force-hdmi       Pi only: force HDMI on at boot even if the projector is off
#   --force-config        overwrite an existing /etc/roomcast/config.toml
#
# Re-running is safe: code, sway config and units are updated; config is kept unless --force-config.
set -euo pipefail

ROOM="" TOKEN="" CHANNELS_URL="" PRELOAD="" AUDIO="" NEW_HOSTNAME="" SITE=""
PI_FORCE_HDMI=0 FORCE_CONFIG=0
USER_NAME="roomcast"

die() { echo "ERROR: $*" >&2; exit 1; }
info() { echo -e "\033[1;33m==>\033[0m $*"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --room) ROOM="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    --site) SITE="$2"; shift 2 ;;
    --channels-url) CHANNELS_URL="$2"; shift 2 ;;
    --preload) PRELOAD="$2"; shift 2 ;;
    --audio) AUDIO="$2"; shift 2 ;;
    --hostname) NEW_HOSTNAME="$2"; shift 2 ;;
    --pi-force-hdmi) PI_FORCE_HDMI=1; shift ;;
    --force-config) FORCE_CONFIG=1; shift ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done

[[ $EUID -eq 0 ]] || die "run as root (sudo)"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ -f "$SRC/roomcastd.py" ]] || die "run from the player/ directory of the roomcast bundle"

# --------------------------------------------------------------------------- site settings
# Precedence: command line > ROOMCAST_* env vars > --site > site.env next to this script.
# The site file is PARSED, never executed: only the keys below are read.
load_site() {   # $1 = file content
  local line key val
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*([A-Z_]+)[[:space:]]*=[[:space:]]*(.*)$ ]] || continue
    key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
    val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
    case "$key" in
      TOKEN)        [[ -n "$TOKEN" ]]        || TOKEN="$val" ;;
      CHANNELS_URL) [[ -n "$CHANNELS_URL" ]] || CHANNELS_URL="$val" ;;
      PRELOAD)      [[ -n "$PRELOAD" ]]      || PRELOAD="$val" ;;
      AUDIO)        [[ -n "$AUDIO" ]]        || AUDIO="$val" ;;
    esac
  done <<< "$1"
}
fetch_site() {  # $1 = source; prints content
  local src="$1"
  if [[ "$src" =~ ^https?:// ]]; then
    if command -v curl >/dev/null; then curl -fsSL "$src"
    elif command -v wget >/dev/null; then wget -qO- "$src"
    else python3 -c 'import sys,urllib.request; sys.stdout.write(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())' "$src"
    fi
  elif [[ "$src" == *:* && ! -e "$src" ]]; then
    # user@host:/path - copy as the admin who ran sudo, so their SSH keys/password are used
    local tmp; tmp="$(mktemp)"
    if [[ -n "${SUDO_USER:-}" ]]; then
      chown "$SUDO_USER" "$tmp"
      sudo -u "$SUDO_USER" scp -q "$src" "$tmp"
    else
      scp -q "$src" "$tmp"
    fi
    cat "$tmp"; rm -f "$tmp"
  else
    cat "$src"
  fi
}
[[ -n "${ROOMCAST_TOKEN:-}" && -z "$TOKEN" ]] && TOKEN="$ROOMCAST_TOKEN"
[[ -n "${ROOMCAST_CHANNELS_URL:-}" && -z "$CHANNELS_URL" ]] && CHANNELS_URL="$ROOMCAST_CHANNELS_URL"
if [[ -n "$SITE" ]]; then
  info "Loading site settings from $SITE"
  SITE_CONTENT="$(fetch_site "$SITE")" || die "could not read site settings from $SITE"
  load_site "$SITE_CONTENT"
fi
if [[ -f "$SRC/site.env" ]]; then
  info "Loading site settings from $SRC/site.env"
  load_site "$(cat "$SRC/site.env")"
fi
PRELOAD="${PRELOAD:-examclock}"
if [[ ! -f /etc/roomcast/config.toml || $FORCE_CONFIG -eq 1 ]]; then
  [[ -n "$ROOM" ]] || die "--room is required for a new install"
  [[ -n "$TOKEN" && -n "$CHANNELS_URL" ]] || die "token / channels URL missing: use --site, or --token and --channels-url"
fi

IS_PI=0
if grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null; then IS_PI=1; fi
ARCH="$(dpkg --print-architecture)"
info "Platform: $(. /etc/os-release; echo "$PRETTY_NAME") / $ARCH / $([[ $IS_PI -eq 1 ]] && echo 'Raspberry Pi' || echo 'PC')"

# --------------------------------------------------------------------------- packages
info "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
PKGS=(sway mpv python3 curl ca-certificates fonts-dejavu-core chromium alsa-utils)
if [[ $IS_PI -eq 0 && ( "$ARCH" == "amd64" || "$ARCH" == "i386" ) ]]; then
  # VA-API drivers for hardware decode (Intel Gen8+ uses iHD; vainfo is for checking)
  PKGS+=(intel-media-va-driver mesa-va-drivers vainfo)
  # Audio firmware for 11th-gen+ Intel laptops (Sound Open Firmware). Lives in non-free-firmware.
  if apt-cache policy firmware-sof-signed 2>/dev/null | grep -q 'Candidate: [0-9]'; then
    PKGS+=(firmware-sof-signed)
  else
    echo "WARNING: firmware-sof-signed not available - enable the non-free-firmware component in"
    echo "         /etc/apt/sources.list if this machine has no sound cards (aplay -l shows nothing)."
  fi
fi
apt-get install -y -q --no-install-recommends "${PKGS[@]}"

python3 - <<'EOF' || die "Python 3.11+ is required (tomllib)"
import sys; assert sys.version_info >= (3, 11)
EOF

# --------------------------------------------------------------------------- user
if ! id "$USER_NAME" >/dev/null 2>&1; then
  info "Creating user $USER_NAME"
  useradd -m -s /bin/bash "$USER_NAME"
  passwd -l "$USER_NAME" >/dev/null
fi
for g in video render audio input; do
  if getent group "$g" >/dev/null; then usermod -aG "$g" "$USER_NAME"; fi
done
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
# Let the admin who ran the installer use roomcastctl without sudo (it reads the token from the config)
if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" && "$SUDO_USER" != "$USER_NAME" ]]; then
  usermod -aG "$USER_NAME" "$SUDO_USER"
  info "Added $SUDO_USER to the $USER_NAME group (log out and back in for roomcastctl to work without sudo)"
fi

# --------------------------------------------------------------------------- files
info "Installing roomcastd"
install -d -m 755 /opt/roomcast
install -m 755 "$SRC/roomcastd.py" /opt/roomcast/roomcastd.py
install -m 755 "$SRC/roomcastctl" /usr/local/bin/roomcastctl
install -d -m 750 -o "$USER_NAME" -g "$USER_NAME" /var/lib/roomcast

install -d -m 755 /etc/roomcast
if [[ ! -f /etc/roomcast/config.toml || $FORCE_CONFIG -eq 1 ]]; then
  info "Writing /etc/roomcast/config.toml"
  esc() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g' -e 's/"/\\\\"/g'; }
  sed -e "s|@ROOM@|$(esc "$ROOM")|" \
      -e "s|@TOKEN@|$(esc "$TOKEN")|" \
      -e "s|@CHANNELS_URL@|$(esc "$CHANNELS_URL")|" \
      -e "s|@PRELOAD@|$(esc "$PRELOAD")|" \
      -e "s|@AUDIO@|$(esc "${AUDIO:-hdmi}")|" \
      "$SRC/config.example.toml" > /etc/roomcast/config.toml
  chown root:"$USER_NAME" /etc/roomcast/config.toml
  chmod 640 /etc/roomcast/config.toml
  if [[ $IS_PI -eq 1 ]]; then
    # mpv's "auto-safe" list excludes V4L2, so the Pi 4 H.264 decoder must be named explicitly
    sed -i 's/^hwdec = .*/hwdec = "v4l2m2m-copy"           # Pi 4 H.264 decoder (bcm2835-codec)/' /etc/roomcast/config.toml
  fi
else
  info "Keeping existing /etc/roomcast/config.toml (use --force-config to replace)"
  if [[ -n "$AUDIO" ]]; then
    info "Setting audio_device = \"$AUDIO\""
    sed -i "s|^audio_device = .*|audio_device = \"$AUDIO\"|" /etc/roomcast/config.toml
  elif grep -q '^audio_device = "auto"' /etc/roomcast/config.toml; then
    info "Switching audio from 'auto' to automatic HDMI detection"
    sed -i 's|^audio_device = "auto".*|audio_device = "hdmi"              # connected HDMI/DP port, detected at playback|' \
      /etc/roomcast/config.toml
  fi
fi
python3 -c 'import tomllib,sys; tomllib.load(open("/etc/roomcast/config.toml","rb"))' \
  || die "/etc/roomcast/config.toml is not valid TOML"

info "Installing sway session for $USER_NAME"
install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" \
  "$HOME_DIR/.config" "$HOME_DIR/.config/sway" "$HOME_DIR/.config/systemd" "$HOME_DIR/.config/systemd/user"
install -m 644 -o "$USER_NAME" -g "$USER_NAME" "$SRC/sway/config" "$HOME_DIR/.config/sway/config"
install -m 644 -o "$USER_NAME" -g "$USER_NAME" "$SRC/systemd/roomcast.service" \
  "$HOME_DIR/.config/systemd/user/roomcast.service"
cat > "$HOME_DIR/.bash_profile" <<'EOF'
# Roomcast: start the kiosk session on the first console. If sway exits, getty logs in again.
if [ -z "${WAYLAND_DISPLAY:-}" ] && [ "$(tty)" = "/dev/tty1" ]; then
  exec sway > "$HOME/sway.log" 2>&1
fi
EOF
chown "$USER_NAME:$USER_NAME" "$HOME_DIR/.bash_profile"

info "Enabling console autologin on tty1"
install -d /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/roomcast-autologin.conf <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin $USER_NAME --noclear %I \$TERM
EOF
# Pi OS ships its own autologin drop-in for the default user - remove it so ours wins
rm -f /etc/systemd/system/getty@tty1.service.d/autologin.conf

# --------------------------------------------------------------------------- power behaviour
info "Disabling sleep/suspend (appliance behaviour)"
systemctl mask -q sleep.target suspend.target hibernate.target hybrid-sleep.target
install -d /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/roomcast.conf <<'EOF'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
HandlePowerKey=poweroff
IdleAction=ignore
EOF

# --------------------------------------------------------------------------- diagnostics + self-recovery
info "Persistent journal, hardware watchdog and health logging"
install -d /etc/systemd/journald.conf.d /etc/systemd/system.conf.d /var/log/journal
cat > /etc/systemd/journald.conf.d/roomcast.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=100M
EOF
# Kernel/system hang -> hardware watchdog reboots the box (Pi bcm2835 watchdog max is ~15 s)
cat > /etc/systemd/system.conf.d/roomcast-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=14
RebootWatchdogSec=2min
EOF
cat > /usr/local/bin/roomcast-health <<'EOF'
#!/bin/sh
# One line every 5 minutes in the journal: network, link, temperature/throttling, load, memory.
gw=$(ip route show default | awk '{print $3; exit}')
if [ -n "$gw" ] && ping -c1 -W2 "$gw" >/dev/null 2>&1; then net=ok; else net=FAIL; fi
links=""
for i in /sys/class/net/e* /sys/class/net/w*; do
  [ -e "$i/operstate" ] && links="$links${i##*/}=$(cat "$i/operstate") "
done
pi=""
if command -v vcgencmd >/dev/null 2>&1; then pi="$(vcgencmd measure_temp) $(vcgencmd get_throttled) "; fi
echo "net=$net gw=$gw ip=$(hostname -I | awk '{print $1}') ${links}${pi}load=$(cut -d' ' -f1 /proc/loadavg) mem_avail_kB=$(awk '/MemAvailable/{print $2}' /proc/meminfo)"
EOF
chmod 755 /usr/local/bin/roomcast-health
cat > /etc/systemd/system/roomcast-health.service <<'EOF'
[Unit]
Description=Roomcast health log line
[Service]
Type=oneshot
ExecStart=/usr/local/bin/roomcast-health
EOF
cat > /etc/systemd/system/roomcast-health.timer <<'EOF'
[Unit]
Description=Roomcast health log every 5 minutes
[Timer]
OnBootSec=1min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable -q --now roomcast-health.timer
systemctl restart systemd-journald

if [[ $IS_PI -eq 1 && $PI_FORCE_HDMI -eq 1 ]]; then
  CMDLINE=/boot/firmware/cmdline.txt
  [[ -f $CMDLINE ]] || CMDLINE=/boot/cmdline.txt
  if ! grep -q "video=HDMI-A-1" "$CMDLINE"; then
    info "Forcing HDMI-A-1 on at boot ($CMDLINE)"
    cp "$CMDLINE" "$CMDLINE.roomcast.bak"
    sed -i '1 s|$| video=HDMI-A-1:1920x1080@60D|' "$CMDLINE"
  fi
fi

if [[ -n "$NEW_HOSTNAME" ]]; then
  info "Setting hostname to $NEW_HOSTNAME"
  hostnamectl set-hostname "$NEW_HOSTNAME"
  if grep -q '^127.0.1.1' /etc/hosts; then
    sed -i "s/^127.0.1.1.*/127.0.1.1\t$NEW_HOSTNAME/" /etc/hosts
  else
    printf '127.0.1.1\t%s\n' "$NEW_HOSTNAME" >> /etc/hosts
  fi
fi

systemctl daemon-reload
systemctl set-default multi-user.target >/dev/null

echo
info "Done. Reboot to start the kiosk:  sudo reboot"
echo "    After boot the display output stays OFF until content is requested."
echo "    Test from any machine:  curl http://$(hostname -I | awk '{print $1}'):8080/status"
echo "    Control page:           http://$(hostname -I | awk '{print $1}'):8080/"
echo "    Logs:                   sudo journalctl _UID=$(id -u $USER_NAME) -f"
if [[ $IS_PI -eq 1 ]]; then
  echo
  echo "    Pi: once the trial config is final, make the SD card read-only:"
  echo "        sudo raspi-config nonint do_overlayfs 0 && sudo reboot"
  echo "    Pi audio: HDMI0 is used automatically; force another with --audio"
fi
