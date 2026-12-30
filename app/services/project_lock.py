"""One change to a project's settings at a time."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Project


async def lock_project(db: AsyncSession, project: Project) -> None:
    """Hold the project until the commit, and read it again. Settings are saved as one block, so
    two people (or a person and the WhatsApp or email reader) saving at the same moment would
    otherwise each write back their own old copy of what the other just changed.

    Take it before changing anything: whatever was set on `project` earlier is read over."""
    await db.refresh(project, with_for_update={"key_share": True})
