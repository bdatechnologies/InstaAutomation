"""Async SQLAlchemy 2.0 database engine and session management."""

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Base ORM declarative class."""


def create_engine_from_url(database_url: str) -> AsyncEngine:
    """Create an async SQLAlchemy engine configured for PostgreSQL or SQLite."""
    if database_url.startswith("sqlite"):
        return create_async_engine(database_url, echo=False)
    return create_async_engine(
        database_url,
        echo=False,
        pool_size=20,
        max_overflow=10,
        pool_pre_ping=True,
        # Helper processes for one big count share /dev/shm, and a database in Docker has 64 MB
        # of it: a few people with big pages open filled it, and the rest got an error. Without
        # them a count takes about as long, and leaves the processor for everyone else.
        connect_args={"server_settings": {"max_parallel_workers_per_gather": "0"}},
    )


_settings = get_settings()
engine: AsyncEngine = create_engine_from_url(_settings.DATABASE_URL)
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding a scoped async database session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


async def room_to_count(db: AsyncSession) -> None:
    """For a report over a long period: until the commit, the database may add things up in
    memory. With its usual 4 MB it writes them to disk and reads them back."""
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SET LOCAL work_mem = '32MB'"))
