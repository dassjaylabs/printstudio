# PrintStudio app: UI + cloud providers + mesh repair + PrusaSlicer. CPU only, runs anywhere.
FROM python:3.11-slim-trixie
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DEBIAN_FRONTEND=noninteractive \
    PRUSA_SLICER=/usr/bin/prusa-slicer DATA_DIR=/data HOST=0.0.0.0 PORT=7860 \
    U2NET_HOME=/data/models/rembg MPLCONFIGDIR=/tmp/mpl PYTHONPATH=/app GRADIO_ANALYTICS_ENABLED=False HF_HUB_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get install -y --no-install-recommends \
        prusa-slicer libgl1 libglu1-mesa libegl1 libxrender1 libxi6 libxkbcommon0 libsm6 libfontconfig1 libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY printstudio ./printstudio
COPY profiles ./profiles
COPY scripts ./scripts
RUN useradd -m -u 1000 studio && mkdir -p /data && chown studio /data
USER studio
EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD curl -fs http://localhost:7860/healthz >/dev/null || exit 1
CMD ["python", "-m", "printstudio"]
