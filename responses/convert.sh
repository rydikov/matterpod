for file in *.mp3; do
  docker run --rm \
    -v "$PWD:/data" \
    linuxserver/ffmpeg \
    -i "/data/$file" \
    -ar 24000 \
    -ac 1 \
    -c:a pcm_s16le \
    "/data/${file%.mp3}.wav"
done