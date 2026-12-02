FROM python:3.12.12-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    VOICE_CONFIG=/app/voice/config.yaml VOICE_MODELS_DIR=/models
RUN apt-get update && apt-get install -y --no-install-recommends libsndfile1 libportaudio2 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY voice/requirements.txt /app/voice/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip pip install -r /app/voice/requirements.txt \
    && pip install --no-deps openwakeword==0.6.0
# openWakeWord declares TFLite unconditionally on Linux. Only its ONNX backend
# is used; all ONNX runtime dependencies are explicitly installed above.
RUN groupadd --gid 10002 mattervoice && useradd --uid 10002 --gid mattervoice --no-create-home mattervoice \
    && mkdir /models /audio /catalog && chown mattervoice:mattervoice /models /audio /catalog

FROM base AS test
COPY voice/requirements-test.txt /app/voice/requirements-test.txt
RUN pip install --no-cache-dir -r /app/voice/requirements-test.txt
COPY voice /app/voice
USER 10002:10002
CMD ["python", "-m", "pytest", "-c", "voice/pyproject.toml", "voice/tests", "-m", "not integration", "-q"]

FROM base AS runtime
COPY voice /app/voice
USER 10002:10002
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["python", "-m", "voice"]
