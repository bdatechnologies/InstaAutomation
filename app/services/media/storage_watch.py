"""Warn the admins before the file storage is full: then no photo or file could be sent."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import get_redis
from app.models.project import Project
from app.models.team import TeamUser
from app.services.alerts import send_alert
from app.services.media.cloudinary_svc import storage_usage
from app.services.notifications import add_notifications

WARN_AT = (95, 80)  # percent, the worst first
FORGET_BELOW = 75  # room was made: the next time it fills up is news again
WARNED_KEY = "instaflow:storage:warned"


async def watch_storage(db: AsyncSession) -> int | None:
    """Ring the admins' bell once for each level. Returns the level it told them about."""
    usage = await storage_usage()
    if not usage or not usage.get("limit"):
        return None
    percent = usage["used"] / usage["limit"] * 100
    r = get_redis()
    warned = int(await r.get(WARNED_KEY) or 0)
    if percent < FORGET_BELOW:
        if warned:
            await r.delete(WARNED_KEY)
        return None
    level = next((at for at in WARN_AT if percent >= at), 0)
    if level <= warned:
        return None
    # One account for all projects, and a bell entry belongs to one: the oldest.
    project_id = await db.scalar(select(Project.id).order_by(Project.id).limit(1))
    if project_id is None:
        return None
    admins = await db.scalars(
        select(TeamUser.username).where(TeamUser.is_admin.is_(True), TeamUser.is_active.is_(True))
    )
    title = "File storage is nearly full" if level == WARN_AT[0] else "File storage is almost full"
    body = (
        f"{percent:.0f}% is used. When it is full, photos and files can't be sent. "
        "Delete old chats with big files to make room."
    )
    people = [get_settings().ADMIN_USERNAME, *admins]
    await add_notifications(db, project_id, people, "storage", "", title, body)
    await db.commit()
    await r.set(WARNED_KEY, str(level))
    await send_alert("storage", title, body)
    return level
