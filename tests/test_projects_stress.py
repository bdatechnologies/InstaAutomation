"""Deleting projects: what goes with them, and what must stay."""

from typing import Any

import fakeredis.aioredis
import pytest
from arq import Retry
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.projects import _clear_project_redis
from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import MediaCache, Message
from app.models.project import Project
from app.services import telegram, whatsapp
from app.services.media.cleanup import project_media
from app.workers.arq_settings import WorkerSettings
from app.workers.tasks import unlink_phones_job

FILE = "https://res.cloudinary.com/demo/image/upload/v1/instaflow/"


async def test_only_the_deleted_projects_counters_go(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    mine = ["instaflow:1:summary", "instaflow:email:bot:1", "instaflow:email:bot:1:a@b.co"]
    others = ["instaflow:12:summary", "instaflow:email:bot:12", "instaflow:email:bot:12:a@b.co"]
    for key in mine + others:
        await fake_redis.set(key, "1")
    await _clear_project_redis(1)
    assert await fake_redis.exists(*mine) == 0
    assert await fake_redis.exists(*others) == 3


async def test_files_of_a_project_are_found(db_session: AsyncSession, project: Project) -> None:
    other = Project(name="Other")
    db_session.add(other)
    await db_session.flush()
    for p in (project, other):
        db_session.add(Lead(project_id=p.id, subscriber_id="v", channel="web"))
    await db_session.flush()
    for p, name in ((project, "a"), (other, "b")):
        db_session.add_all([
            Message(project_id=p.id, subscriber_id="v", role="lead", created_at_ms=1,
                    attachments=[{"type": "image", "url": f"{FILE}{name}.png"}]),
            Message(project_id=p.id, subscriber_id="v", role="lead", created_at_ms=2, text="hi"),
            Message(project_id=p.id, subscriber_id="v", role="lead", created_at_ms=3,
                    mid=f"mid-{name}"),
            MediaCache(mid=f"mid-{name}", media_type="image",
                       cloudinary_url=f"{FILE}saved-{name}.png"),
        ])
    await db_session.commit()
    assert await project_media(db_session, project) == [f"{FILE}a.png", f"{FILE}saved-a.png"]
    # The records of its saved copies are gone; the other project's stay.
    assert (await db_session.scalars(select(MediaCache.mid))).all() == ["mid-b"]


class _Queue:
    def __init__(self) -> None:
        self.jobs: list[tuple[Any, ...]] = []

    async def enqueue_job(self, *job: Any, **_: Any) -> None:
        self.jobs.append(job)


async def test_a_deleted_projects_phones_are_unlinked(
    api_client: AsyncClient, db_session: AsyncSession, project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linked = Project(name="Linked", whatsapp_settings={"status": "linked"},
                     telegram_settings={"status": "off"})
    plain = Project(name="Plain")
    db_session.add_all([linked, plain])
    await db_session.commit()
    ids = linked.id, plain.id
    s = get_settings()
    await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    queue = _Queue()
    app = api_client._transport.app  # type: ignore[attr-defined]
    monkeypatch.setattr(app.state, "arq", queue, raising=False)
    for pid in ids:
        assert (await api_client.delete(f"/api/projects/{pid}")).status_code == 204
    assert queue.jobs == [("unlink_phones_job", ids[0], ["whatsapp"])]
    names = [getattr(f, "name", getattr(f, "__name__", "")) for f in WorkerSettings.functions]
    assert "unlink_phones_job" in names


async def test_unlinking_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []

    async def works(project_id: int) -> dict[str, Any]:
        done.append(f"telegram {project_id}")
        return {}

    async def down(project_id: int) -> dict[str, Any]:
        raise whatsapp.WhatsAppError("not reachable")

    monkeypatch.setattr(telegram, "service_configured", lambda: True)
    monkeypatch.setattr(whatsapp, "service_configured", lambda: True)
    monkeypatch.setattr(telegram, "service_logout", works)
    monkeypatch.setattr(whatsapp, "service_logout", down)
    with pytest.raises(Retry):
        await unlink_phones_job({"job_try": 1}, 7, ["whatsapp", "telegram"])
    assert done == ["telegram 7"]
    monkeypatch.setattr(whatsapp, "service_configured", lambda: False)
    await unlink_phones_job({"job_try": 2}, 7, ["whatsapp"])  # not set up here: nothing to wait for
