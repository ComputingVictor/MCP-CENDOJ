FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    CENDOJ_HEADLESS=true \
    CENDOJ_MAX_CONCURRENCY=1 \
    CENDOJ_QUEUE_TIMEOUT_SECONDS=60 \
    CENDOJ_DATA_DIR=/tmp/cendoj \
    HOST=0.0.0.0 \
    PORT=10000

WORKDIR /app

# Install Python dependencies and Chromium with required OS libraries
COPY requirements.txt .
RUN DEBIAN_FRONTEND=noninteractive pip install --upgrade pip \
    && pip install -r requirements.txt \
    && DEBIAN_FRONTEND=noninteractive playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright \
    && rm -rf /var/lib/apt/lists/*

# Create non-root runtime user (UID 1000 matches Render persistent disk ownership)
RUN useradd --uid 1000 --create-home --shell /bin/bash appuser \
    && mkdir -p /tmp/cendoj \
    && chown -R appuser:appuser /app /tmp/cendoj

COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser run.py LICENSE README.md ./

USER appuser

EXPOSE 10000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '10000') + '/healthz', timeout=3)"

CMD ["python", "run.py", "api"]
