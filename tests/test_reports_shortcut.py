"""Reports go straight to the chats of a small project: the numbers must not depend on it."""

import time

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import chat_rounds
from tests.test_chat_access import _admin

MIN = 60_000


async def test_same_report_for_few_and_many_chats(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project(name="Brand")
    db_session.add(project)
    await db_session.commit()
    api_client.headers["X-Project-Id"] = str(project.id)
    await _admin(api_client)
    start = int(time.time() * 1000) - 60 * MIN
    for sub, wait, test_chat in (("web:a", 2, False), ("web:b", 6, False), ("web:t", 40, True)):
        db_session.add(Lead(project_id=project.id, subscriber_id=sub, channel="web",
                            is_test=test_chat))
        for role, at in (("lead", start), ("agent", start + wait * MIN)):
            db_session.add(Message(project_id=project.id, subscriber_id=sub, role=role, text="hi",
                                   author="admin" if role == "agent" else None, created_at_ms=at))
    await db_session.commit()

    few = (await api_client.get("/api/reports?days=7")).json()
    monkeypatch.setattr(chat_rounds, "FEW_CHATS", 0)
    many = (await api_client.get("/api/reports?days=7")).json()
    assert few == many
    # Read a few chats at a time, or (with very many) all of them in one go.
    monkeypatch.setattr(chat_rounds, "AT_ONCE", 1)
    assert (await api_client.get("/api/reports?days=7")).json() == few
    monkeypatch.setattr(chat_rounds, "MANY_CHATS", 0)
    assert (await api_client.get("/api/reports?days=7")).json() == few
    # The test chat is in neither: not its messages, nor its 40-minute wait.
    assert few["summary"]["conversations"] == 2 and few["summary"]["human_replies"] == 2
    assert few["summary"]["median_human_reply_ms"] == 4 * MIN


async def test_report_of_a_project_without_chats(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project = Project(name="Empty")
    db_session.add(project)
    await db_session.commit()
    api_client.headers["X-Project-Id"] = str(project.id)
    await _admin(api_client)
    report = await api_client.get("/api/reports?days=7")
    assert report.status_code == 200 and report.json()["summary"]["conversations"] == 0
