"""Rate limiting (slowapi / limits).

Keyed by client IP (uvicorn runs with ``--proxy-headers`` so this is the real client behind Render's proxy).
``RATE_LIMIT_STORAGE`` defaults to in-process memory; point it at Redis (``redis://...``) to share
limits across several instances.
"""
from slowapi import Limiter
from slowapi.util import get_remote_address

from backend.settings import settings

limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[settings.rate_limit_default],
    storage_uri=settings.rate_limit_storage,
    enabled=settings.rate_limit_enabled,
    headers_enabled=False,
)

# per-route budgets
AUTH_LIMIT = "10/minute"
REGISTER_LIMIT = "5/minute"
ANALYZE_LIMIT = "6/minute"
INGEST_LIMIT = "120/minute"
