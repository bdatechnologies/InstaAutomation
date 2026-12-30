"""Tell the bot its knowledge changed, safely when several jobs do it at once."""

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.models.project import Project
from app.services.project_lock import lock_project


async def lock_knowledge(db: AsyncSession, project: Project) -> None:
    """One change to a project's knowledge at a time, until the caller commits. Without it, two
    teammates saving at once both find nothing there yet and both save. Take it before touching
    any document or Q&A row, always in that order, so two changes never wait for each other.
    `project` is read again too: its rules may have changed since the request began."""
    await lock_project(db, project)


async def bump_knowledge_version(db: AsyncSession, project: Project) -> None:
    """Add one to the project's knowledge version in the database itself (caller commits).

    "Read, add one, save" loses a change when two jobs overlap (two uploads at once, or a
    Q&A deleted while a document is read): both save the same number and the bot keeps its
    stale search index. Doing the +1 in SQL can't lose one.
    """
    new = await db.scalar(
        update(Project)
        .where(Project.id == project.id)
        .values(knowledge_version=Project.knowledge_version + 1)
        .returning(Project.knowledge_version)
    )
    if new is not None:
        set_committed_value(project, "knowledge_version", new)
