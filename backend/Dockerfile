FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser . .

# Create persistent writable data directory for runtime SQLite files and lock down static catalogs
RUN mkdir -p /app/data \
    && chown -R appuser:appuser /app/data \
    && if [ -f /app/problems.db ]; then chown root:root /app/problems.db && chmod 444 /app/problems.db; fi \
    && if [ -f /app/interview_problems.db ]; then chown root:root /app/interview_problems.db && chmod 444 /app/interview_problems.db; fi \
    && if [ -f /app/real_world_problems.db ]; then chown root:root /app/real_world_problems.db && chmod 444 /app/real_world_problems.db; fi

USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8080/health || exit 1

CMD exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='127.0.0.1'
