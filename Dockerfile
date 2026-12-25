FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=5000 \
    HOME=/app \
    XDG_CACHE_HOME=/app/cache

# Node solves the YouTube JavaScript challenge inside yt-dlp.
# FFmpeg comes with imageio-ffmpeg; ca-certificates is needed for HTTPS.
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt gunicorn

COPY app.py engine.py analysis.py ./
COPY templates ./templates
COPY static ./static

# One worker only: jobs and download links live in memory.
# Threads keep searches, analysis and downloads running in parallel.
RUN useradd --system --uid 10001 --home-dir /app aura \
    && mkdir -p /app/downloads /app/cache \
    && chown -R aura:aura /app/downloads /app/cache
USER aura

EXPOSE 5000

CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "16", "--timeout", "600", "app:app"]
