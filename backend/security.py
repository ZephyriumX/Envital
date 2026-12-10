"""Passwords (Argon2id), access tokens (JWT, HS256), device API keys and the FastAPI auth dependencies.

* Browser / dashboard clients sign in with ``POST /auth/login`` and send ``Authorization: Bearer <jwt>``.
* Devices send ``X-API-Key: evk_...``. A key can only ingest data for its own account.
* Every token carries the account's ``token_version``; changing the password bumps it, which revokes
  all tokens issued before.
"""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from pwdlib import PasswordHash
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session
from backend.models import Account, ApiKey
from backend.settings import settings

ALGORITHM = "HS256"
ISSUER = "envital-api"
API_KEY_PREFIX = "evk_"

_hasher = PasswordHash.recommended()          # Argon2id with library-recommended parameters
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))   # equalises timing when the email is unknown

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

_UNAUTHORIZED = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not authenticated",
                              headers={"WWW-Authenticate": "Bearer"})


def new_id() -> str:
    return uuid.uuid4().hex


# ------------------------------------------------------------------ passwords
def hash_password_sync(password: str) -> str:
    return _hasher.hash(password)


async def hash_password(password: str) -> str:
    """Argon2 is deliberately slow (~50 ms of CPU); run it in a thread so the event loop keeps serving."""
    return await run_in_threadpool(_hasher.hash, password)


async def verify_password(password: str, hashed: Optional[str]) -> tuple[bool, Optional[str]]:
    return await run_in_threadpool(_verify_sync, password, hashed)


def _verify_sync(password: str, hashed: Optional[str]) -> tuple[bool, Optional[str]]:
    """Returns (ok, new_hash_if_parameters_changed)."""
    if not hashed:
        _hasher.verify(password, _DUMMY_HASH)
        return False, None
    try:
        return _hasher.verify_and_update(password, hashed)
    except Exception:
        return False, None


# ------------------------------------------------------------------ JWT
def create_access_token(account: Account) -> tuple[str, int]:
    ttl = settings.access_token_minutes * 60
    now = datetime.now(timezone.utc)
    payload = {"sub": account.id, "ver": account.token_version or 0, "adm": bool(account.is_admin),
               "iat": now, "nbf": now, "exp": now + timedelta(seconds=ttl), "iss": ISSUER, "jti": secrets.token_hex(8)}
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM), ttl


def _decode(token: str) -> dict:
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM], issuer=ISSUER,
                          options={"require": ["exp", "iat", "sub", "iss"]})
    except jwt.PyJWTError:
        raise _UNAUTHORIZED


# ------------------------------------------------------------------ API keys
def generate_api_key() -> tuple[str, str, str]:
    """Returns (plaintext_key, prefix, sha256_hex). The plaintext is shown to the user once."""
    prefix = secrets.token_hex(4)
    key = f"{API_KEY_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"
    return key, prefix, hash_api_key(key)


def hash_api_key(key: str) -> str:
    # keys carry 256 bits of randomness, so a fast hash is sufficient (no brute-force risk)
    return hashlib.sha256(key.encode()).hexdigest()


# ------------------------------------------------------------------ dependencies
async def _account_from_jwt(token: str, session: AsyncSession) -> Account:
    claims = _decode(token)
    acc = await session.get(Account, claims["sub"])
    if not acc or not acc.is_active or (acc.token_version or 0) != claims.get("ver"):
        raise _UNAUTHORIZED
    return acc


async def current_account(request: Request, token: Optional[str] = Depends(oauth2_scheme),
                          session: AsyncSession = Depends(get_session)) -> Account:
    """Signed-in user (JWT only)."""
    if not token:
        raise _UNAUTHORIZED
    acc = await _account_from_jwt(token, session)
    request.state.account_id = acc.id
    return acc


async def ingest_account(request: Request, token: Optional[str] = Depends(oauth2_scheme),
                         api_key: Optional[str] = Depends(api_key_header),
                         session: AsyncSession = Depends(get_session)) -> Account:
    """Signed-in user or a device API key (ingest endpoints only)."""
    if token:
        acc = await _account_from_jwt(token, session)
    elif api_key and api_key.startswith(API_KEY_PREFIX):
        key = await session.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(api_key), ApiKey.revoked_at.is_(None)))
        acc = await session.get(Account, key.account_id) if key else None
        if not acc or not acc.is_active:
            raise _UNAUTHORIZED
        await session.execute(update(ApiKey).where(ApiKey.id == key.id).values(last_used_at=datetime.now(timezone.utc)))
    else:
        raise _UNAUTHORIZED
    request.state.account_id = acc.id
    return acc


async def admin_account(acc: Account = Depends(current_account)) -> Account:
    if not acc.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin only")
    return acc


def resolve_user_id(user_id: Optional[str], acc: Account) -> str:
    """'me' (or nothing) means the caller. Only admins may read another user's data."""
    if not user_id or user_id == "me" or user_id == acc.id:
        return acc.id
    if acc.is_admin:
        return user_id
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="you can only access your own data")
