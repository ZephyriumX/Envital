"""Runtime settings, read once from the environment.

Production (``ENV=production``) refuses to start without a strong ``SECRET_KEY`` and turns demo seeding
off unless it is explicitly enabled.
"""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("envital.settings")


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None or v == "" else v.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    v = os.getenv(name)
    return default if not v else int(v)


@dataclass(frozen=True)
class Settings:
    env: str = field(default_factory=lambda: os.getenv("ENV", "development").lower())
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))
    access_token_minutes: int = field(default_factory=lambda: _int("ACCESS_TOKEN_MINUTES", 60))
    allow_registration: bool = field(default_factory=lambda: _bool("ALLOW_REGISTRATION", True))
    admin_email: str = field(default_factory=lambda: os.getenv("ADMIN_EMAIL", "").strip().lower())
    admin_password: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD", ""))
    cors_origins: List[str] = field(default_factory=lambda: [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()])
    rate_limit_storage: str = field(default_factory=lambda: os.getenv("RATE_LIMIT_STORAGE", "memory://"))
    rate_limit_default: str = field(default_factory=lambda: os.getenv("RATE_LIMIT_DEFAULT", "300/minute"))
    rate_limit_enabled: bool = field(default_factory=lambda: _bool("RATE_LIMIT_ENABLED", True))
    max_body_bytes: int = field(default_factory=lambda: _int("MAX_BODY_BYTES", 5 * 1024 * 1024))
    min_tile_users: int = field(default_factory=lambda: _int("MIN_TILE_USERS", 3))
    cache_ttl_seconds: int = field(default_factory=lambda: _int("CACHE_TTL_SECONDS", 30))
    db_pool_size: int = field(default_factory=lambda: _int("DB_POOL_SIZE", 5))
    db_max_overflow: int = field(default_factory=lambda: _int("DB_MAX_OVERFLOW", 10))
    log_json: bool = field(default_factory=lambda: _bool("LOG_JSON", os.getenv("ENV", "").lower() == "production"))

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def demo_seed_enabled(self) -> bool:
        return _bool("ENABLE_DEMO_SEED", not self.is_production)


def _load() -> Settings:
    s = Settings()
    if len(s.secret_key) < 32:
        if s.is_production:
            raise RuntimeError("SECRET_KEY must be set to at least 32 characters when ENV=production")
        # development: a per-process random key (tokens stop working on restart, which is fine locally)
        object.__setattr__(s, "secret_key", secrets.token_urlsafe(48))
        logger.warning("SECRET_KEY not set; using a random development key")
    if s.is_production and s.cors_origins == ["*"]:
        logger.warning("CORS_ORIGINS is '*' in production; set it to your dashboard origin(s)")
    return s


settings = _load()
