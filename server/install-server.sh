#!/usr/bin/env bash
# Roomcast media server installer - MediaMTX + test pattern + YouTube restream.
# Target: a small Debian 12/13 or Ubuntu 22.04+ VM (2 vCPU / 2 GB is plenty; the test
# pattern is the only thing that encodes). Needs outbound HTTPS to github.com once.
#
#   sudo ./install-server.sh --publish-password 'encoder-password' [--mediamtx-version v1.x.y]
#
# Re-running upgrades MediaMTX and scripts; existing /etc/mediamtx/mediamtx.yml is kept.
set -euo pipefail

PUBLISH_PASSWORD="" MTX_VERSION=""
die() { echo "ERROR: $*" >&2; exit 1; }
info() { echo -e "\033[1;33m==>\033[0m $*"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --publish-password) PUBLISH_PASSWORD="$2"; shift 2 ;;
    --mediamtx-version) MTX_VERSION="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done
[[ $EUID -eq 0 ]] || die "run as root (sudo)"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ ! -f /etc/mediamtx/mediamtx.yml ]]; then
  [[ -n "$PUBLISH_PASSWORD" ]] || die "--publish-password is required for a new install"
fi

info "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends ffmpeg fonts-dejavu-core curl ca-certificates tar python3-venv

# --------------------------------------------------------------------------- MediaMTX
case "$(dpkg --print-architecture)" in
  amd64) ARCHES=(amd64) ;;
  arm64) ARCHES=(arm64 arm64v8) ;;
  armhf) ARCHES=(armv7) ;;
  *) die "unsupported architecture" ;;
esac
if [[ -z "$MTX_VERSION" ]]; then
  # follow the /releases/latest redirect to find the tag (avoids the rate-limited API)
  MTX_VERSION="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/bluenviron/mediamtx/releases/latest | sed 's|.*/tag/||')"
  [[ "$MTX_VERSION" == v* ]] || die "could not determine latest MediaMTX version; pass --mediamtx-version"
fi
info "Installing MediaMTX $MTX_VERSION"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
GOT=0
for a in "${ARCHES[@]}"; do
  URL="https://github.com/bluenviron/mediamtx/releases/download/${MTX_VERSION}/mediamtx_${MTX_VERSION}_linux_${a}.tar.gz"
  if curl -fsSL "$URL" -o "$TMP/mtx.tgz"; then GOT=1; break; fi
done
[[ $GOT -eq 1 ]] || die "download failed for $MTX_VERSION"
tar -xzf "$TMP/mtx.tgz" -C "$TMP" mediamtx
install -m 755 "$TMP/mediamtx" /usr/local/bin/mediamtx

if ! id mediamtx >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/mediamtx --create-home --shell /usr/sbin/nologin mediamtx
fi

install -d -m 755 /etc/mediamtx
if [[ ! -f /etc/mediamtx/mediamtx.yml ]]; then
  info "Writing /etc/mediamtx/mediamtx.yml"
  esc() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g' -e 's/"/\\\\"/g'; }
  sed "s|@PUBLISH_PASSWORD@|$(esc "$PUBLISH_PASSWORD")|" "$SRC/mediamtx.yml" > /etc/mediamtx/mediamtx.yml
  chown root:mediamtx /etc/mediamtx/mediamtx.yml
  chmod 640 /etc/mediamtx/mediamtx.yml
else
  info "Keeping existing /etc/mediamtx/mediamtx.yml"
fi

# --------------------------------------------------------------------------- scripts
info "Installing test pattern and restream tools"
install -d -m 755 /opt/roomcast-server
install -m 755 "$SRC/testpattern.sh" /opt/roomcast-server/testpattern.sh
install -m 755 "$SRC/restream.sh" /opt/roomcast-server/restream.sh
install -m 755 "$SRC/obs-control.py" /opt/roomcast-server/obs-control.py
if [[ ! -x /opt/roomcast-server/venv/bin/python ]]; then
  python3 -m venv /opt/roomcast-server/venv
fi
/opt/roomcast-server/venv/bin/pip install -q --upgrade pip streamlink obsws-python

install -d -m 755 /etc/roomcast-restream
if [[ ! -f /etc/roomcast-restream/youtube.env ]]; then
  cat > /etc/roomcast-restream/youtube.env <<'EOF'
# YouTube live, pulled on demand by MediaMTX (path "youtube") while any room is watching.
# Use the channel's /live URL - it always resolves to whatever is live right now.
SOURCE_URL="https://www.youtube.com/@REPLACE_WITH_HANDLE/live"
QUALITY="1080p,720p,best"
EOF
fi
if [[ ! -f /etc/roomcast-restream/obs-hall.env ]]; then
  cat > /etc/roomcast-restream/obs-hall.env <<'EOF'
# Hall PC running OBS - Tools > WebSocket Server Settings (enable, port 4455, set a password)
OBS_HOST=REPLACE_WITH_HALL_PC_IP
OBS_PORT=4455
OBS_PASSWORD=REPLACE_ME
# stream = OBS Stream button sends to this server
# record = OBS Recording output (Custom FFmpeg -> URL) sends here; Stream stays free for YouTube
OBS_OUTPUT=stream
EOF
fi
chown root:mediamtx /etc/roomcast-restream/*.env
chmod 640 /etc/roomcast-restream/*.env
# Restreams used to be always-on systemd services; MediaMTX now starts them on demand.
for u in $(systemctl list-units --all --plain --no-legend 'roomcast-restream@*' | awk '{print $1}'); do
  systemctl disable --now "$u" || true
done

install -m 644 "$SRC/systemd/mediamtx.service" /etc/systemd/system/mediamtx.service
install -m 644 "$SRC/systemd/roomcast-restream@.service" /etc/systemd/system/roomcast-restream@.service
systemctl daemon-reload
systemctl enable -q mediamtx
systemctl restart mediamtx
sleep 2
systemctl --no-pager --lines=5 status mediamtx || true

IP="$(hostname -I | awk '{print $1}')"
echo
info "Done"
cat <<EOF
  Test pattern (players):   rtsp://$IP:8554/test
  Browser preview:          http://$IP:8888/test/  (HLS)   http://$IP:8889/test/  (WebRTC)
  Hall encoder, SRT:        srt://$IP:8890?streamid=publish:hall:publisher:<password>
  Hall encoder, RTMP:       rtmp://$IP:1935/hall?user=publisher&pass=<password>
  YouTube (on demand):      edit /etc/roomcast-restream/youtube.env (channel /live URL)
  Hall via OBS (on demand): edit /etc/roomcast-restream/obs-hall.env (OBS WebSocket details)
  (.env changes apply the next time a room requests the feed; restart mediamtx only after editing mediamtx.yml)
  Firewall (if enabled):    TCP 8554 1935 8888 8889, UDP 8890 8189
EOF
