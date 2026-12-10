"""Envital+ FastAPI application."""
from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text

from backend.auth import ensure_admin
from backend.auth import router as auth_router
from backend.clustering import router as clustering_router
from backend.database import SessionLocal, init_db
from backend.ratelimit import limiter
from backend.routes import router as api_router
from backend.settings import settings
from envital_core import DISCLAIMER, __version__


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname,
               "logger": record.name, "msg": record.getMessage()}
        for k in ("request_id", "method", "path", "status", "duration_ms", "account_id"):
            if hasattr(record, k):
                out[k] = getattr(record, k)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter() if settings.log_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger("envital")
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    root.propagate = False


_configure_logging()
logger = logging.getLogger("envital.api")
access_log = logging.getLogger("envital.access")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    async with SessionLocal() as session:
        await ensure_admin(session)
    logger.info("database ready (env=%s)", settings.env)
    yield


app = FastAPI(
    title="Envital+ API",
    version=__version__,
    description="Context-aware wearable anomaly detection (research prototype, not a medical device). " + DISCLAIMER
                + "\n\nSign in with **Authorize** (email + password) to call the data endpoints.",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1024)   # timelines / GeoJSON compress ~5-10x
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
                   allow_methods=["GET", "POST", "DELETE"], allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Request-ID"],
                   expose_headers=["X-Request-ID"], max_age=600)

_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
_API_CSP = "default-src 'none'; frame-ancestors 'none'"


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Request id, body-size limit, security headers and one structured access-log line per request."""
    rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex
    started = time.perf_counter()
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > settings.max_body_bytes:
        response = JSONResponse({"detail": "request body too large"}, status_code=413)
    else:
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("unhandled error", extra={"request_id": rid})
            response = JSONResponse({"detail": "internal server error", "request_id": rid}, status_code=500)
    h = response.headers
    h["X-Request-ID"] = rid
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Cross-Origin-Opener-Policy"] = "same-origin"
    h["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
    if not request.url.path.startswith(_DOCS_PATHS):
        h["Content-Security-Policy"] = _API_CSP
        h.setdefault("Cache-Control", "no-store")
    if settings.is_production:
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if request.url.path != "/health":
        access_log.info("%s %s %s", request.method, request.url.path, response.status_code, extra={
            "request_id": rid, "method": request.method, "path": request.url.path, "status": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "account_id": getattr(request.state, "account_id", None)})
    return response


app.include_router(auth_router)
app.include_router(api_router)
app.include_router(clustering_router)


@app.get("/health", tags=["meta"])
@limiter.exempt
async def health():
    """Liveness + database check (used by the platform health check)."""
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
        db = "ok"
    except Exception:
        logger.exception("health check: database unreachable")
        return JSONResponse({"status": "degraded", "database": "unreachable", "version": __version__}, status_code=503)
    return {"status": "ok", "database": db, "version": __version__}


@app.get("/", tags=["meta"])
async def root():
    return {"name": "Envital+ API", "version": __version__, "docs": "/docs", "disclaimer": DISCLAIMER}
