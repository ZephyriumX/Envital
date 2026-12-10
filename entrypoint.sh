#!/usr/bin/env bash
# Apply DB migrations, then start the API. Honors $PORT (Render / Fly / Railway set it).
set -euo pipefail

echo "Applying database migrations..."
python -m alembic upgrade head

echo "Starting Envital+ API on port ${PORT:-8000}..."
exec uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
