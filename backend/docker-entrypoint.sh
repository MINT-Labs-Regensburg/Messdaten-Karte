#!/bin/sh
# Migrationen anwenden, dann den API-Server starten.
# Mehrere Worker sind möglich (WEB_CONCURRENCY): Rate-Limits, Live-Ereignisse und Heatmap-Cache
# liegen in Redis (REDIS_URL), nicht im Prozessspeicher.
set -eu

alembic upgrade head

exec uvicorn app.main:create_app --factory \
    --host 0.0.0.0 --port 8000 --workers "${WEB_CONCURRENCY:-1}" \
    --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}"
