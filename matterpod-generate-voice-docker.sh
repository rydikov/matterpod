#!/usr/bin/env bash
set -euo pipefail

VOICE=${VOICE:-ru-RU-SvetlanaNeural}
OUT=${1:-./responses}
IMAGE=matterpod-voice-generator:local
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd -P)

# Build a local image containing both edge-tts and ffmpeg.
docker build -t "$IMAGE" - <<'DOCKERFILE'
FROM python:3.12-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir edge-tts
DOCKERFILE

# Generate audio in the container and write WAV files to the host.
docker run --rm -i \
  --user "$(id -u):$(id -g)" \
  -e "VOICE=$VOICE" \
  -v "$OUT:/responses" \
  "$IMAGE" bash -s <<'CONTAINER'
set -euo pipefail
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
while IFS='|' read -r name phrase; do
  [ -n "$name" ] || continue
  printf 'Generating %s.wav\n' "$name"
  edge-tts --voice "$VOICE" --rate=-5% --pitch=-5Hz \
    --text "$phrase" --write-media "$TMP/voice.mp3"
  ffmpeg -nostdin -hide_banner -loglevel error -y \
    -i "$TMP/voice.mp3" -ar 24000 -ac 1 -c:a pcm_s16le "/responses/$name.wav"
done <<'PHRASES'
success|Готово.
listening|Слушаю.
speech_error|Я не расслышала.
intent_error|Я не поняла.
repeat|Повтори, пожалуйста.
not_found|Не могу найти это устройство.
unavailable|Устройство не отвечает.
execution_error|Не получилось.
processing|Одну секунду.
cancelled|Хорошо, отменяю.
startup|Я на связи.
PHRASES
CONTAINER
printf 'WAV files: %s\n' "$OUT"
