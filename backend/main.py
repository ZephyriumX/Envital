"""Envital+ FastAPI application."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.clustering import router as clustering_router
from backend.database import init_db
from backend.routes import router as api_router
from envital_core import DISCLAIMER, __version__

logger = logging.getLogger("envital.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("database ready")
    yield


app = FastAPI(
    title="Envital+ API",
    version=__version__,
    description="Context-aware wearable anomaly detection (research prototype, not a medical device). " + DISCLAIMER,
    lifespan=lifespan,
)

origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False, allow_methods=["*"], allow_headers=["*"])

app.include_router(api_router)
app.include_router(clustering_router)


@app.get("/health", tags=["meta"])
async def health():
    return {"status": "ok", "version": __version__}


@app.get("/", tags=["meta"])
async def root():
    return {"name": "Envital+ API", "version": __version__, "docs": "/docs", "disclaimer": DISCLAIMER}
