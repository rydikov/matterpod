#!/usr/bin/env bash

set -e

./generate-wav.sh "$*"

curl -fsS 'http://127.0.0.1:8000/api/v1/pipeline?execute=true' -F 'file=@russian.wav'