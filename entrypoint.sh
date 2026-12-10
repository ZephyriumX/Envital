#!/usr/bin/env bash
# Apply DB migrations, then start the API. Honors $PORT (Render / Fly / Railway set it).
# WEB_CONCURRENCY = uvicorn worker processes (default 2; each needs ~150 MB with pandas/scikit-learn loaded).
set -euo pipefail

echo "Applying database migrations..."
python -m alembic upgrade head

echo "Starting Envital+ API on port ${PORT:-8000} with ${WEB_CONCURRENCY:-2} worker(s)..."
exec uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers "${WEB_CONCURRENCY:-2}" \
  --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}" --no-server-header --no-access-log --timeout-keep-alive 15
