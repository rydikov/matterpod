#!/usr/bin/env bash

set -e

./generate-wav.sh "$*"

voice_url="${MATTERPOD_VOICE_URL:-http://127.0.0.1:8000}"
curl -fsS "${voice_url%/}/api/v1/pipeline?execute=true&play_feedback=true" -F 'file=@russian.wav'
