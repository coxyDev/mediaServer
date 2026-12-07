#!/usr/bin/env bash
# Pull an external live stream (YouTube etc.) ONCE and republish it on the LAN.
#
# Normally run by MediaMTX as `runOnDemand` (see mediamtx.yml): it starts when the first classroom
# picks the channel and is stopped when the last one leaves, so nothing is pulled from the internet
# while nobody is watching.
#
# Usage: restream.sh <name>     reads /etc/roomcast-restream/<name>.env
#
#   SOURCE_URL   Your channel's live URL - always points at whatever is live right now:
#                  https://www.youtube.com/@YourHandle/live
#                  https://www.youtube.com/channel/UCxxxxxxxxxxxxxxxxxxxxxx/live
#                or a specific video URL.
#   QUALITY      streamlink quality list, default "1080p,720p,best"
#
# Publishes to rtsp://localhost:$RTSP_PORT/$MTX_PATH (set by MediaMTX), else to /<name>.
# Video/audio are copied, not re-encoded (YouTube live is H.264/AAC), so CPU use is tiny.
# If the channel isn't live, streamlink exits; rooms show "waiting" and retry until it is.
set -uo pipefail
NAME="${1:?usage: restream.sh <name>}"
ENV_FILE="/etc/roomcast-restream/${NAME}.env"
[[ -r "$ENV_FILE" ]] || { echo "restream: missing $ENV_FILE" >&2; exit 1; }
# shellcheck disable=SC1090
source "$ENV_FILE"
: "${SOURCE_URL:?SOURCE_URL not set in $ENV_FILE}"
QUALITY="${QUALITY:-1080p,720p,best}"
TARGET="rtsp://localhost:${RTSP_PORT:-8554}/${MTX_PATH:-$NAME}"
STREAMLINK="${STREAMLINK:-/opt/roomcast-server/venv/bin/streamlink}"
FFMPEG="${FFMPEG:-ffmpeg}"

echo "restream: $SOURCE_URL ($QUALITY) -> $TARGET"

# Run the pipeline in its own process group so that when MediaMTX stops us,
# streamlink and ffmpeg both go too (no orphans holding the YouTube connection open).
export SOURCE_URL QUALITY TARGET STREAMLINK FFMPEG
setsid bash -c '
  set -o pipefail
  "$STREAMLINK" --stdout --retry-open 2 --hls-live-edge 3 "$SOURCE_URL" "$QUALITY" \
    | "$FFMPEG" -hide_banner -loglevel warning -i pipe:0 -map 0:v:0 -map "0:a:0?" -c copy \
        -f rtsp -rtsp_transport tcp "$TARGET"
' &
PGID=$!

stop() {
  kill -TERM -- "-$PGID" 2>/dev/null
  sleep 2
  kill -KILL -- "-$PGID" 2>/dev/null
  exit 0
}
trap stop INT TERM

wait "$PGID"
rc=$?
echo "restream: source ended (exit $rc)"
exit "$rc"
