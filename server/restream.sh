#!/usr/bin/env bash
# Pull one external live stream (YouTube etc.) ONCE and republish it on the LAN.
# Usage: restream.sh <name>     reads /etc/roomcast-restream/<name>.env
#
#   SOURCE_URL   e.g. https://www.youtube.com/watch?v=XXXXXXXX  or a channel's /live URL
#   QUALITY      streamlink quality list, default "1080p,720p,best"
#   TARGET_PATH  MediaMTX path to publish to, default = <name>
#
# Video/audio are copied, not re-encoded (YouTube live is already H.264/AAC), so CPU use is tiny.
# systemd restarts this whenever the source ends or drops.
set -euo pipefail
NAME="${1:?usage: restream.sh <name>}"
ENV_FILE="/etc/roomcast-restream/${NAME}.env"
[[ -r "$ENV_FILE" ]] || { echo "missing $ENV_FILE" >&2; exit 1; }
# shellcheck disable=SC1090
source "$ENV_FILE"
: "${SOURCE_URL:?SOURCE_URL not set in $ENV_FILE}"
QUALITY="${QUALITY:-1080p,720p,best}"
TARGET_PATH="${TARGET_PATH:-$NAME}"
STREAMLINK=/opt/roomcast-server/venv/bin/streamlink

echo "restreaming $SOURCE_URL ($QUALITY) -> rtsp://localhost:8554/$TARGET_PATH"
set -o pipefail
"$STREAMLINK" --stdout --retry-streams 5 --retry-max 0 "$SOURCE_URL" "$QUALITY" \
  | ffmpeg -hide_banner -loglevel warning -i pipe:0 -map 0:v:0 -map 0:a:0? -c copy \
      -f rtsp -rtsp_transport tcp "rtsp://localhost:8554/${TARGET_PATH}"
