"""One change at a time: to a project's settings, or to the teammate accounts."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Project


async def lock_project(db: AsyncSession, project: Project) -> None:
    """Hold the project until the commit, and read it again. Settings are saved as one block, so
    two people (or a person and the WhatsApp or email reader) saving at the same moment would
    otherwise each write back their own old copy of what the other just changed.

    Take it before changing anything: whatever was set on `project` earlier is read over."""
    await db.refresh(project, with_for_update={"key_share": True})


async def lock_projects(db: AsyncSession) -> None:
    """Until the commit, nobody else deletes a project: two at the same moment each saw the
    other's still there, and none was left."""
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(select(func.pg_advisory_xact_lock(7_301_403)))


async def lock_accounts(db: AsyncSession) -> None:
    """Until the commit, nobody else adds, changes or removes a teammate. Two admins doing so at
    the same moment made the same person twice, or got an error for a change that was fine.

    Read what you are about to change after this. With `lock_project`: that one first."""
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(select(func.pg_advisory_xact_lock(7_301_402)))
