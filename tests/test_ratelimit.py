import asyncio

import httpx

from backend.database import engine
from backend.main import app
from backend.ratelimit import limiter


async def _hammer(n):
    codes = []
    await engine.dispose()   # pooled asyncpg connections belong to the previous event loop
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            for _ in range(n):
                r = await c.post("/auth/login", data={"username": "x@example.com", "password": "wrong-password"})
                codes.append(r.status_code)
    return codes


def test_login_is_rate_limited():
    limiter.reset()
    limiter.enabled = True
    try:
        codes = asyncio.run(_hammer(12))
    finally:
        limiter.enabled = False
        limiter.reset()
    assert codes[:10] == [401] * 10 and codes[-1] == 429
