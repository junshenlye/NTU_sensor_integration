#!/bin/sh
set -eu

DEVICE=${1:-/dev/video0}
DURATION=${2:-10}
OUTPUT=${3:-camera_$(date +%Y%m%d_%H%M%S).mp4}
SIZE=${VIDEO_SIZE:-1280x720}
FPS=${FRAME_RATE:-30}

if [ ! -e "$DEVICE" ]; then
    echo "Camera device not found: $DEVICE" >&2
    exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "ffmpeg is required but is not installed." >&2
    exit 1
fi

echo "Recording $DEVICE at ${SIZE}, ${FPS} fps for ${DURATION}s..."
ffmpeg \
    -hide_banner \
    -loglevel warning \
    -f v4l2 \
    -input_format mjpeg \
    -video_size "$SIZE" \
    -framerate "$FPS" \
    -i "$DEVICE" \
    -t "$DURATION" \
    -an \
    -c:v copy \
    -y "$OUTPUT"

echo "Saved video to: $OUTPUT"
