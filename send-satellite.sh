#!/bin/sh
set -eu

usage() {
    cat <<'EOF'
Использование:
  MATTERPOD_SATELLITE_KEY=… ./send-satellite.sh "Алиса, выключи свет" [request_id]
  MATTERPOD_SATELLITE_KEY=… ./send-satellite.sh command.wav [request_id]
  MATTERPOD_SATELLITE_KEY=… ./send-satellite.sh heartbeat
  MATTERPOD_SATELLITE_KEY=… ./send-satellite.sh watch

MATTERPOD_URL по умолчанию — http://127.0.0.1:8080.
Для генерации WAV из текста нужны macOS и Docker.
После таймаута используйте тот же request_id с тем же WAV.
Путь к сгенерированному WAV сохраняется в выводе скрипта.
EOF
}

if [ "$#" -eq 0 ] || [ "$1" = "--help" ] || [ "$1" = "-h" ]; then
    usage
    exit 0
fi
if [ "$#" -gt 2 ]; then
    usage >&2
    exit 2
fi
case "$1" in
    heartbeat|watch)
        if [ "$#" -ne 1 ]; then
            usage >&2
            exit 2
        fi
        ;;
esac

: "${MATTERPOD_SATELLITE_KEY:?Задайте ключ сателлита в MATTERPOD_SATELLITE_KEY}"
case "$MATTERPOD_SATELLITE_KEY" in
    *[!a-zA-Z0-9_-]*) printf '%s\n' "Недопустимый формат ключа." >&2; exit 2 ;;
esac

base=${MATTERPOD_URL:-http://127.0.0.1:8080}
endpoint="${base%/}/api/satellite/v1"

post() {
    printf 'Authorization: Bearer %s\n' "$MATTERPOD_SATELLITE_KEY" |
        curl --silent --show-error --fail-with-body --connect-timeout 5 --header @- "$@"
}

heartbeat() {
    post --max-time 5 --request POST "$endpoint/heartbeat"
}

if [ "$1" = "heartbeat" ]; then
    heartbeat
    printf '\n'
    exit
fi

if [ "$1" != "watch" ]; then
    case "$1" in
        *.wav|*.WAV|/*|./*|../*) wav=$1 ;;
        *)
            if [ -f "$1" ]; then
                wav=$1
            else
                generated_dir=$(mktemp -d "${TMPDIR:-/tmp}/matterpod-satellite.XXXXXX")
                wav="$generated_dir/command.wav"
                ./generate-wav.sh "$1" "$wav"
            fi
            ;;
    esac
    case "$wav" in
        /*) ;;
        *) wav=./$wav ;;
    esac
    if [ ! -f "$wav" ] || [ ! -r "$wav" ]; then
        printf 'Не удалось открыть WAV: %s\n' "$wav" >&2
        exit 2
    fi
fi

reply=$(heartbeat)
interval=$(printf '%s\n' "$reply" | sed -n 's/.*"heartbeat_interval_s"[[:space:]]*:[[:space:]]*\([1-9][0-9]*\).*/\1/p')
: "${interval:=15}"

heartbeat_loop() {
    while :; do
        sleep "$interval" &
        sleeper=$!
        trap 'kill "$sleeper" 2>/dev/null || :; exit 0' HUP INT TERM
        wait "$sleeper"
        heartbeat && printf '\n'
    done
}

if [ "$1" = "watch" ]; then
    printf '%s\n' "$reply"
    heartbeat_loop
    exit
fi

request_id=${2:-}
if [ -z "$request_id" ]; then
    if command -v uuidgen >/dev/null 2>&1; then
        request_id=$(uuidgen)
    else
        request_id=$(openssl rand -hex 16)
    fi
fi
case "$request_id" in
    *[!a-zA-Z0-9._:-]*) printf '%s\n' "Недопустимый формат request_id." >&2; exit 2 ;;
esac
if [ "${#request_id}" -gt 64 ]; then
    printf '%s\n' "request_id длиннее 64 символов." >&2
    exit 2
fi
printf 'X-Request-ID: %s\n' "$request_id" >&2
heartbeat_loop >/dev/null &
loop=$!
trap 'kill "$loop" 2>/dev/null || :; wait "$loop" 2>/dev/null || :' EXIT
trap 'exit 130' INT
trap 'exit 143' HUP TERM
quoted_wav=$(printf '%s' "$wav" | sed 's/[\\"]/\\&/g')
result=0
post --max-time 245 --header "X-Request-ID: $request_id" \
    --form "file=@\"$quoted_wav\";type=audio/wav" "$endpoint/commands" || result=$?
printf '\n'
exit "$result"
