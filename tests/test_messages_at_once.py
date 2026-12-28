"""Two messages handled at the same moment: neither may be lost, and none saved twice.

The tests share one database session, so the "other" message is saved at the exact point where
the two used to collide.
"""

import time
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import conversations, whatsapp
from app.workers import tasks
from tests.test_webhook_routing import dm, sent  # noqa: F401 - a fixture


async def _texts(db: AsyncSession, sid: str) -> list[str]:
    rows = await db.scalars(select(Message.text).where(Message.subscriber_id == sid).order_by(Message.id))
    return list(rows)


async def _other_saves(db: AsyncSession, pid: int, sid: str, text: str, mid: str, **lead: Any) -> None:
    await db.execute(insert(Lead).values(project_id=pid, subscriber_id=sid, **lead))
    await db.execute(
        insert(Message).values(
            project_id=pid, subscriber_id=sid, role="lead", text=text, mid=mid,
            attachments=[], created_at_ms=int(time.time() * 1000),
        )
    )


@pytest.fixture
async def project(db_session: AsyncSession) -> Project:
    row = Project(name="A", ig_token="tok", ig_user_id="acct")
    db_session.add(row)
    await db_session.commit()
    return row


async def test_new_instagram_customer_writes_twice_at_once(
    db_session: AsyncSession, fake_redis: Any, sent: Any, project: Project,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_profile(token: str, user_id: str) -> None:
        if not await _texts(db_session, "fan"):
            await _other_saves(db_session, project.id, "fan", "Hi", "m1")

    monkeypatch.setattr(tasks, "fetch_profile", slow_profile)
    entry = dm("acct", "fan", "What is the price?", "m2")
    await tasks.process_webhook_payload({}, {"object": "instagram", "entry": [entry]}, 1)
    assert await _texts(db_session, "fan") == ["Hi", "What is the price?"]


async def test_instagram_repeat_does_not_lose_the_next_message(
    db_session: AsyncSession, fake_redis: Any, sent: Any, project: Project,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_profile(token: str, user_id: str) -> None:
        if not await _texts(db_session, "fan"):
            await _other_saves(db_session, project.id, "fan", "Hi", "m1")

    monkeypatch.setattr(tasks, "fetch_profile", slow_profile)
    entry = dm("acct", "fan", "Hi", "m1")  # the very message that was just saved
    entry["messaging"] += dm("acct", "fan", "New one", "m2")["messaging"]
    await tasks.process_webhook_payload({}, {"object": "instagram", "entry": [entry]}, 1)
    assert await _texts(db_session, "fan") == ["Hi", "New one"]


@pytest.mark.parametrize(("mid", "expected"), [("w2", ["Hi", "Price?"]), ("w1", ["Hi"])])
async def test_new_whatsapp_customer_writes_twice_at_once(
    db_session: AsyncSession, fake_redis: Any, project: Project,
    monkeypatch: pytest.MonkeyPatch, mid: str, expected: list[str],
) -> None:
    sid = whatsapp.subscriber_id_for("919800000001", "919800000001@c.us")
    real = conversations.add_contact

    async def after_the_other(db: AsyncSession, lead: Lead) -> tuple[Lead, bool]:
        await _other_saves(db, project.id, sid, "Hi", "w1", channel="whatsapp")
        return await real(db, lead)

    monkeypatch.setattr(whatsapp, "add_contact", after_the_other)
    event = {"id": mid, "chat": "919800000001@c.us", "number": "919800000001", "text": "Price?"}
    await whatsapp.import_message(db_session, project, event)
    assert await _texts(db_session, sid) == expected
