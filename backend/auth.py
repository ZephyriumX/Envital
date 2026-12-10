"""Accounts: sign-up, sign-in, profile, password change, account deletion and device API keys."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session
from backend.models import Account, AlertRecord, ApiKey, RawEvent, RecoveryRecord, UserWindow
from backend.ratelimit import AUTH_LIMIT, REGISTER_LIMIT, limiter
from backend.security import (create_access_token, current_account, generate_api_key, hash_password, new_id,
                              verify_password)
from backend.settings import settings

logger = logging.getLogger("envital.auth")
router = APIRouter(prefix="/auth", tags=["auth"])

MAX_KEYS_PER_ACCOUNT = 10


class Password(BaseModel):
    password: str = Field(..., min_length=10, max_length=128)

    @field_validator("password")
    @classmethod
    def _strength(cls, v: str) -> str:
        if v.strip() != v or len(set(v)) < 5:
            raise ValueError("password is too weak")
        return v


class RegisterIn(Password):
    email: EmailStr
    display_name: Optional[str] = Field(None, max_length=100)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(..., max_length=128)
    new_password: str = Field(..., min_length=10, max_length=128)


class DeleteAccountIn(BaseModel):
    password: str = Field(..., max_length=128)


class ApiKeyIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)


def account_out(a: Account) -> dict:
    return {"id": a.id, "email": a.email, "display_name": a.display_name, "is_admin": bool(a.is_admin),
            "created_at": a.created_at.isoformat() if a.created_at else None}


def _token_response(acc: Account) -> dict:
    token, ttl = create_access_token(acc)
    token_type = "bearer"  # nosec B105 - OAuth2 token type, not a secret
    return {"access_token": token, "token_type": token_type, "expires_in": ttl, "account": account_out(acc)}


@router.post("/register", status_code=status.HTTP_201_CREATED)
@limiter.limit(REGISTER_LIMIT)
async def register(request: Request, body: RegisterIn, session: AsyncSession = Depends(get_session)):
    """Create an account and return an access token."""
    if not settings.allow_registration:
        raise HTTPException(status_code=403, detail="registration is closed")
    if settings.admin_email and body.email.lower() == settings.admin_email:
        raise HTTPException(status_code=409, detail="an account with this email already exists")
    acc = Account(id=new_id(), email=body.email.lower(), password_hash=await hash_password(body.password),
                  display_name=body.display_name, is_admin=False, is_active=True, token_version=0)
    session.add(acc)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="an account with this email already exists")
    await session.refresh(acc)
    logger.info("account registered id=%s", acc.id)
    return _token_response(acc)


@router.post("/login")
@limiter.limit(AUTH_LIMIT)
async def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), session: AsyncSession = Depends(get_session)):
    """OAuth2 password flow: ``username`` is the email. Use the Authorize button in /docs."""
    acc = await session.scalar(select(Account).where(Account.email == form.username.strip().lower()))
    ok, new_hash = await verify_password(form.password[:128], acc.password_hash if acc else None)
    if not acc or not ok or not acc.is_active:
        logger.info("failed login")
        raise HTTPException(status_code=401, detail="incorrect email or password", headers={"WWW-Authenticate": "Bearer"})
    values = {"last_login_at": datetime.now(timezone.utc)}
    if new_hash:
        values["password_hash"] = new_hash
    await session.execute(update(Account).where(Account.id == acc.id).values(**values))
    await session.commit()
    return _token_response(acc)


@router.get("/me")
async def me(acc: Account = Depends(current_account)):
    return account_out(acc)


@router.post("/change-password")
@limiter.limit(AUTH_LIMIT)
async def change_password(request: Request, body: ChangePasswordIn, acc: Account = Depends(current_account),
                          session: AsyncSession = Depends(get_session)):
    """Change the password and sign out every other session (all earlier tokens stop working)."""
    ok, _ = await verify_password(body.current_password, acc.password_hash)
    if not ok:
        raise HTTPException(status_code=401, detail="current password is incorrect")
    Password(password=body.new_password)  # same strength rules as sign-up
    acc.password_hash = await hash_password(body.new_password)
    acc.token_version = (acc.token_version or 0) + 1
    await session.commit()
    return _token_response(acc)


@router.delete("/me")
@limiter.limit(AUTH_LIMIT)
async def delete_me(request: Request, body: DeleteAccountIn, acc: Account = Depends(current_account),
                    session: AsyncSession = Depends(get_session)):
    """Delete the account and every piece of health data stored for it."""
    ok, _ = await verify_password(body.password, acc.password_hash)
    if not ok:
        raise HTTPException(status_code=401, detail="password is incorrect")
    counts = {}
    for model in (RawEvent, UserWindow, AlertRecord, RecoveryRecord):
        res = await session.execute(delete(model).where(model.user_id == acc.id))
        counts[model.__tablename__] = res.rowcount
    await session.execute(delete(ApiKey).where(ApiKey.account_id == acc.id))
    await session.execute(delete(Account).where(Account.id == acc.id))
    await session.commit()
    logger.info("account deleted id=%s", acc.id)
    return {"status": "deleted", "deleted_rows": counts}


# ------------------------------------------------------------------ device API keys
@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
async def create_api_key(body: ApiKeyIn, acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    """Create an ingest-only key for a device. The key is shown once; store it safely."""
    n = await session.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.account_id == acc.id, ApiKey.revoked_at.is_(None)))
    if n >= MAX_KEYS_PER_ACCOUNT:
        raise HTTPException(status_code=400, detail=f"at most {MAX_KEYS_PER_ACCOUNT} active keys")
    key, prefix, digest = generate_api_key()
    row = ApiKey(id=new_id(), account_id=acc.id, name=body.name, prefix=prefix, key_hash=digest)
    session.add(row)
    await session.commit()
    return {"id": row.id, "name": row.name, "prefix": prefix, "api_key": key,
            "note": "Send it as the X-API-Key header to /ingest_event or /ingest_batch. It will not be shown again."}


@router.get("/api-keys")
async def list_api_keys(acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(ApiKey).where(ApiKey.account_id == acc.id).order_by(ApiKey.created_at))).scalars().all()
    return {"keys": [{"id": k.id, "name": k.name, "prefix": k.prefix, "created_at": k.created_at.isoformat() if k.created_at else None,
                      "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                      "revoked": k.revoked_at is not None} for k in rows]}


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(key_id: str, acc: Account = Depends(current_account), session: AsyncSession = Depends(get_session)):
    res = await session.execute(update(ApiKey).where(ApiKey.id == key_id, ApiKey.account_id == acc.id, ApiKey.revoked_at.is_(None))
                                .values(revoked_at=datetime.now(timezone.utc)))
    await session.commit()
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="key not found")
    return {"status": "revoked", "id": key_id}


async def ensure_admin(session: AsyncSession) -> None:
    """Create (or promote) the admin named by ADMIN_EMAIL / ADMIN_PASSWORD at startup."""
    if not settings.admin_email or not settings.admin_password:
        return
    acc = await session.scalar(select(Account).where(Account.email == settings.admin_email))
    if acc is None:
        session.add(Account(id=new_id(), email=settings.admin_email, password_hash=await hash_password(settings.admin_password),
                            display_name="Administrator", is_admin=True, is_active=True, token_version=0))
        logger.info("admin account created")
    elif not acc.is_admin:
        # Never promote a self-registered account: someone else may have signed up with this address first.
        logger.error("ADMIN_EMAIL belongs to an existing non-admin account; refusing to promote it. "
                     "Use a different ADMIN_EMAIL or delete that account first.")
        return
    try:
        await session.commit()
    except IntegrityError:   # another worker created it first
        await session.rollback()
