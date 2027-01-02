"""The Activity list. Only the main admin account sees it, not teammates made admins."""

from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_main_admin
from app.core.database import get_db
from app.models.audit import AuditLog
from app.services.audit import enrich_entry, load_actor_directory, query_feed, render_csv

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
async def list_activity(
    before: int | None = Query(None, ge=1, le=2**31 - 1),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, Any] = Depends(get_main_admin),
) -> list[dict[str, Any]]:
    """Newest first. `before` (an id) gives the ones older than that."""
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if before is not None:
        stmt = stmt.where(AuditLog.id < before)
    directory = await load_actor_directory(db)
    return [enrich_entry(r, directory) for r in (await db.scalars(stmt)).all()]


@router.get("/feed")
async def activity_feed(
    q: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=32),
    role: str | None = Query(None, max_length=32),
    username: str | None = Query(None, max_length=64),
    project: str | None = Query(None, max_length=128),
    days: int | None = Query(None, ge=1, le=365),
    from_ms: int | None = Query(None, ge=0),
    to_ms: int | None = Query(None, ge=0),
    before: int | None = Query(None, ge=1, le=2**31 - 1),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, Any] = Depends(get_main_admin),
) -> dict[str, Any]:
    """Filtered, enriched activity feed with server-side counts and 180-day facets."""
    return await query_feed(
        db,
        q=q,
        category=category,
        role=role,
        username=username,
        project=project,
        days=days,
        from_ms=from_ms,
        to_ms=to_ms,
        before=before,
        limit=limit,
        paginate=True,
    )


@router.get("/export")
async def export_activity_csv(
    q: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=32),
    role: str | None = Query(None, max_length=32),
    username: str | None = Query(None, max_length=64),
    project: str | None = Query(None, max_length=128),
    days: int | None = Query(None, ge=1, le=365),
    from_ms: int | None = Query(None, ge=0),
    to_ms: int | None = Query(None, ge=0),
    tz_offset_min: int | None = Query(None, ge=-840, le=840),
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, Any] = Depends(get_main_admin),
) -> Response:
    """Export matching activity entries as formula-injection-safe RFC 4180 CSV."""
    data = await query_feed(
        db,
        q=q,
        category=category,
        role=role,
        username=username,
        project=project,
        days=days,
        from_ms=from_ms,
        to_ms=to_ms,
        paginate=False,
    )
    body = render_csv(data["items"], tz_offset_min=tz_offset_min)
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="activity-log.csv"'},
    )
