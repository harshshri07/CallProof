FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    CALLPROOF_DATA_DIR=/app/data \
    CALLPROOF_HOST=0.0.0.0 \
    CALLPROOF_TIMEZONE=America/Los_Angeles \
    PORT=43129

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 callproof \
    && mkdir -p /app/data \
    && chown callproof:callproof /app/data

COPY src ./src
COPY web ./web
COPY evals ./evals

USER callproof
VOLUME ["/app/data"]
EXPOSE 43129

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '43129') + '/api/health', timeout=3)"

CMD ["python", "-m", "callproof"]
