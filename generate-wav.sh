#!/bin/sh

set -eu

TEXT="${1:?Usage: $0 \"Text\" [output.wav] [voice]}"
OUTPUT="${2:-russian.wav}"
VOICE="${3:-Milena}"
FFMPEG_IMAGE="${FFMPEG_IMAGE:-jrottenberg/ffmpeg:7.1-alpine}"

for CMD in say docker; do
    if ! command -v "$CMD" >/dev/null 2>&1; then
        echo "Error: $CMD is not installed" >&2
        exit 1
    fi
done

TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

say -v "$VOICE" -o "$TMP_DIR/speech.aiff" "$TEXT"

docker run --rm \
    --network none \
    -v "$TMP_DIR:/audio" \
    "$FFMPEG_IMAGE" \
    -hide_banner -loglevel error -y \
    -i /audio/speech.aiff \
    -ar 16000 \
    -ac 1 \
    -c:a pcm_s16le \
    /audio/output.wav

cp "$TMP_DIR/output.wav" "$OUTPUT"

echo "Generated: $OUTPUT"