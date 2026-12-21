#!/usr/bin/env bash

set -e

if [[ -z "${MATTERPOD_SSH_HOST:-}" && -z "${MATTERPOD_VOICE_URL:-}" && -n "${MATTERPOD_URL:-}" ]]; then
    printf '%s\n' 'Для удалённого голосового сервиса задайте MATTERPOD_SSH_HOST (например, arc) или MATTERPOD_VOICE_URL.' >&2
    exit 2
fi

./generate-wav.sh "$*"

if [[ -n "${MATTERPOD_SSH_HOST:-}" ]]; then
    exec ssh -T -- "$MATTERPOD_SSH_HOST" \
        "curl -fsS 'http://127.0.0.1:8000/api/v1/pipeline?execute=true&play_feedback=true' -F 'file=@-;filename=russian.wav;type=audio/wav'" < russian.wav
fi

voice_url="${MATTERPOD_VOICE_URL:-http://127.0.0.1:8000}"
printf '%s\n' "$voice_url"
curl -fsS "${voice_url%/}/api/v1/pipeline?execute=true&play_feedback=true" -F 'file=@russian.wav'
