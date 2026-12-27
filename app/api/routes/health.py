"""Health check endpoint verifying PostgreSQL and Redis connectivity."""

from fastapi import APIRouter, Depends, Response, status
from opentelemetry.instrumentation.utils import suppress_instrumentation
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Return service health for Coolify / Docker healthchecks."""
    db_ok = "ok"
    redis_ok = "ok"

    try:
        with suppress_instrumentation():
            await db.execute(text("SELECT 1"))
    except Exception:
        db_ok = "error"

    try:
        r = get_redis()
        await r.ping()
    except Exception:
        redis_ok = "error"

    if db_ok != "ok" or redis_ok != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "degraded", "postgres": db_ok, "redis": redis_ok}

    return {"status": "ok", "postgres": db_ok, "redis": redis_ok}
