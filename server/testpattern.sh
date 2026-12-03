#!/usr/bin/env bash
# 1080p30 test pattern + 1 kHz tone with the server's wall clock burned in.
# Started by MediaMTX (runOnInit) - publishes to rtsp://localhost:$RTSP_PORT/$MTX_PATH
# Latency check: photograph the classroom projector next to a phone showing the same NTP time.
set -euo pipefail
FONT=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf
exec ffmpeg -hide_banner -loglevel warning -re \
  -f lavfi -i "testsrc2=size=1920x1080:rate=30" \
  -f lavfi -i "sine=frequency=1000:sample_rate=48000" \
  -vf "drawtext=fontfile=${FONT}:text='%{localtime\:%T}':fontsize=140:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=20:x=(w-tw)/2:y=h-th-80" \
  -c:v libx264 -preset veryfast -tune zerolatency -profile:v high -pix_fmt yuv420p \
  -b:v 4M -maxrate 4M -bufsize 4M -g 30 -keyint_min 30 \
  -c:a aac -b:a 128k -ar 48000 \
  -f rtsp -rtsp_transport tcp "rtsp://localhost:${RTSP_PORT:-8554}/${MTX_PATH:-test}"
