"""The red number on Inbox (the bell's unread messages) and the unread chats in its list agree."""

import time

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import Message
from app.models.notification import Notification
from app.models.project import Project

CHAT = "web:unread"


async def _chat_with_news(api_client: AsyncClient, db: AsyncSession) -> int:
    s = get_settings()
    await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    project = Project(name="Unread")
    db.add(project)
    await db.flush()
    at = int(time.time() * 1000) - 5000
    db.add(Lead(project_id=project.id, subscriber_id=CHAT, channel="web"))
    await db.flush()
    db.add_all([
        Message(
            project_id=project.id, subscriber_id=CHAT, role="lead", text="hi", created_at_ms=at
        ),
        Notification(
            username=s.ADMIN_USERNAME, project_id=project.id, kind="message",
            subscriber_id=CHAT, title="New message", body="hi", created_at_ms=at + 20,
        ),
    ])
    await db.commit()
    api_client.headers["X-Project-Id"] = str(project.id)
    return project.id


async def _numbers(api_client: AsyncClient, pid: int) -> tuple[int, int]:
    """(unread chats in the list, the red number on Inbox)."""
    rows = (await api_client.get("/api/inbox/threads")).json()
    bell = (await api_client.get(f"/api/notifications?current={pid}")).json()
    return sum(1 for r in rows if r["unread_count"]), bell["unread_messages"]


async def test_reading_a_chat_clears_its_bell(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    pid = await _chat_with_news(api_client, db_session)
    assert await _numbers(api_client, pid) == (1, 1)
    # Back to the browser tab with this chat open: only this is sent.
    await api_client.post(f"/api/inbox/threads/{CHAT}/seen")
    assert await _numbers(api_client, pid) == (0, 0)


async def test_mark_as_read_and_unread_change_both(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    pid = await _chat_with_news(api_client, db_session)
    url = f"/api/inbox/threads/{CHAT}/unread"
    await api_client.post(url, json={"unread": False})
    assert await _numbers(api_client, pid) == (0, 0)
    await api_client.post(url, json={"unread": True})
    assert await _numbers(api_client, pid) == (1, 1)


async def test_a_mention_stays_until_the_chat_is_opened(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    pid = await _chat_with_news(api_client, db_session)
    db_session.add(Notification(
        username=get_settings().ADMIN_USERNAME, project_id=pid, kind="mention",
        subscriber_id=CHAT, title="Mentioned", body="@admin", created_at_ms=1,
    ))
    await db_session.commit()
    await api_client.post(f"/api/inbox/threads/{CHAT}/unread", json={"unread": False})
    bell = (await api_client.get(f"/api/notifications?current={pid}")).json()
    assert (bell["unread"], bell["unread_messages"]) == (1, 0)
