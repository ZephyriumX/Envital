"""Async database layer.

* Default: local SQLite (``sqlite+aiosqlite``) so the whole project runs with zero setup.
* Production: set ``DATABASE_URL`` to a Postgres URL.  ``postgres://`` and ``postgresql://``
  (what Render / Neon / Supabase hand out) are rewritten to the asyncpg driver automatically.
"""
from __future__ import annotations

import os
from typing import AsyncGenerator

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

from backend.settings import settings

load_dotenv()


def _split(url: str):
    base, _, query = url.partition("?")
    return base, [q for q in query.split("&") if q]


def normalise_url(url: str | None) -> str:
    """Async URL for the app (aiosqlite / asyncpg)."""
    if not url:
        path = os.getenv("SQLITE_PATH", "./envital.db")
        return f"sqlite+aiosqlite:///{path}"
    if url.startswith("sqlite:///") and "aiosqlite" not in url:
        return url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
    if url.startswith(("postgres://", "postgresql://", "postgresql+psycopg2://")):
        url = "postgresql+asyncpg://" + url.split("://", 1)[1]
    if url.startswith("postgresql+asyncpg"):
        base, params = _split(url)
        ssl = any(p.startswith("sslmode=") and p.split("=", 1)[1] not in ("disable", "allow", "prefer") for p in params)
        # asyncpg does not understand libpq-only parameters (sslmode, channel_binding, ...)
        params = [p for p in params if not p.startswith(("sslmode=", "channel_binding="))]
        if ssl and not any(p.startswith("ssl=") for p in params):
            params.append("ssl=require")
        url = base + ("?" + "&".join(params) if params else "")
    return url


DATABASE_URL = normalise_url(os.getenv("DATABASE_URL"))
IS_SQLITE = DATABASE_URL.startswith("sqlite")

engine_kwargs = {"future": True, "echo": False}
if not IS_SQLITE:
    # pre_ping + recycle survive serverless Postgres (Neon) closing idle connections
    engine_kwargs.update(pool_pre_ping=True, pool_recycle=300,
                         pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow)
engine = create_async_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
Base = declarative_base()


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """Create tables if missing (Alembic is the source of truth for production schema changes)."""
    from backend import models  # noqa: F401  (register tables)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


def sync_url() -> str:
    """Sync (psycopg2 / sqlite) URL for Alembic, derived from the *original* DATABASE_URL."""
    raw = os.getenv("DATABASE_URL")
    if not raw:
        return DATABASE_URL.replace("+aiosqlite", "")
    if raw.startswith("sqlite"):
        return raw.replace("+aiosqlite", "")
    rest = raw.split("://", 1)[1]
    base, params = _split("x://" + rest)
    params = [p for p in params if not p.startswith("ssl=")]
    return "postgresql+psycopg2://" + base.split("://", 1)[1] + ("?" + "&".join(params) if params else "")
