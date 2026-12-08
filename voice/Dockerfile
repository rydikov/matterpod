FROM python:3.12.12-slim-bookworm AS edge-deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential git cmake ninja-build pkg-config nlohmann-json3-dev ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# The SDK pins llama.cpp and applies its GigaEdge MTP patches.
WORKDIR /sdk
RUN git init -q && git fetch --depth 1 https://github.com/salute-developers/giga-edge-sdk.git 2b6ffad3c4f07be7a1447f267c1e12009698c6eb \
    && git checkout -q FETCH_HEAD
RUN case "$(uname -m)" in aarch64) arch=linux_aarch64 ;; x86_64) arch=linux_x86_64 ;; *) exit 1 ;; esac \
    && tools/scripts/build_giga_edge.sh --target-os "$arch" --module "llm function_calling" \
       --build-llama-cpp --llama-cpp-preset portable --skip-tests --deps-only --jobs 3 \
    && ln -s "/sdk/build_${arch}/install" /sdk/deps

FROM edge-deps AS edge-builder
COPY voice/native /adapter
RUN git apply /adapter/decoded-stop.patch \
    && cmake -S /adapter -B /adapter/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_PREFIX_PATH=/sdk/deps && cmake --build /adapter/build --target matterpod-gigaedge -j3 \
    && install -D /adapter/build/matterpod-gigaedge /out/bin/matterpod-gigaedge \
    && mkdir -p /out/lib && find -L /sdk/deps -type f -name '*.so*' -exec cp -L '{}' /out/lib/ \;

FROM python:3.12.12-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    VOICE_CONFIG=/app/voice/config.yaml VOICE_MODELS_DIR=/models
RUN apt-get update && apt-get install -y --no-install-recommends alsa-utils libsndfile1 libportaudio2 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY voice/requirements.txt /app/voice/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip pip install -r /app/voice/requirements.txt \
    && pip install --no-deps openwakeword==0.6.0
# openWakeWord declares TFLite unconditionally on Linux. Only its ONNX backend
# is used; all ONNX runtime dependencies are explicitly installed above.
RUN groupadd --gid 10002 mattervoice && useradd --uid 10002 --gid mattervoice --no-create-home mattervoice \
    && mkdir /models /audio /catalog && chown mattervoice:mattervoice /models /audio /catalog
COPY responses/success.wav responses/intent_error.wav /app/responses/

FROM base AS test
COPY voice/requirements-test.txt /app/voice/requirements-test.txt
RUN pip install --no-cache-dir -r /app/voice/requirements-test.txt
COPY voice /app/voice
USER 10002:10002
CMD ["python", "-m", "pytest", "-c", "voice/pyproject.toml", "voice/tests", "-m", "not integration", "-q"]

FROM base AS runtime
COPY --from=edge-builder /out/ /usr/local/
COPY --from=edge-deps /sdk/LICENSE /sdk/NOTICE /usr/local/share/licenses/giga-edge-sdk/

RUN ldconfig
COPY voice /app/voice
USER 10002:10002
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["python", "-m", "voice"]
