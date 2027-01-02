"""Teammates see notes, tags, pins and stars change at once; website visitors never do.
And a quoted reply that is tried again is sent once."""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import QueryParams

from app.api.routes import inbox, widget
from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project

SID = "web:ana"
CHAT = f"/api/inbox/threads/{SID}"


@pytest.fixture
async def chat(api_client: AsyncClient, db_session: AsyncSession) -> Message:
    project = Project(name="Brand")
    db_session.add(project)
    await db_session.commit()
    db_session.add(Lead(project_id=project.id, subscriber_id=SID, channel="web", first_name="Ana"))
    message = Message(project_id=project.id, subscriber_id=SID, role="lead", text="hi",
                      created_at_ms=1000)
    db_session.add(message)
    await db_session.commit()
    s = get_settings()
    api_client.headers["X-Project-Id"] = str(project.id)
    signed_in = await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    assert signed_in.status_code == 200
    return message


@pytest.fixture
def news(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    heard: list[tuple[str, dict[str, Any]]] = []

    async def publish(_project: int, _sid: str, kind: str, data: dict[str, Any]) -> None:
        heard.append((kind, data))

    monkeypatch.setattr(inbox, "publish_inbox_event", publish)
    return heard


@pytest.mark.parametrize("step", ["add", "delete"])
async def test_a_new_or_deleted_note_is_told(
    api_client: AsyncClient, chat: Message, news: list[tuple[str, dict[str, Any]]], step: str
) -> None:
    note = (await api_client.post(f"{CHAT}/notes", json={"text": "call back"})).json()
    if step == "delete":
        news.clear()
        await api_client.delete(f"{CHAT}/notes/{note['id']}")
    assert news == [("note.updated", {"note_id": note["id"]})]


@pytest.mark.parametrize("step", ["add", "remove"])
async def test_a_tag_is_told_only_when_it_changed(
    api_client: AsyncClient, chat: Message, news: list[tuple[str, dict[str, Any]]], step: str
) -> None:
    await api_client.post(f"{CHAT}/tags", json={"tag": "vip"})
    if step == "remove":
        news.clear()
        await api_client.delete(f"{CHAT}/tags", params={"tag": "vip"})
        await api_client.delete(f"{CHAT}/tags", params={"tag": "vip"})  # already gone
    assert news == [("chat.tags", {})]


@pytest.mark.parametrize(
    ("what", "key"), [("pins", "pinned_messages"), ("stars", "starred_messages")]
)
@pytest.mark.parametrize("step", ["add", "remove"])
async def test_pins_and_stars_come_with_the_new_list(
    api_client: AsyncClient, chat: Message, news: list[tuple[str, dict[str, Any]]],
    what: str, key: str, step: str,
) -> None:
    await api_client.post(f"{CHAT}/{what}", json={"message_id": chat.id})
    if step == "remove":
        news.clear()
        await api_client.delete(f"{CHAT}/{what}/{chat.id}")
    [(kind, data)] = news
    assert kind == f"chat.{what}"
    assert [m["message_id"] for m in data[key]] == ([chat.id] if step == "add" else [])


async def test_unpinning_everything_is_told(
    api_client: AsyncClient, chat: Message, news: list[tuple[str, dict[str, Any]]]
) -> None:
    await api_client.delete(f"{CHAT}/pins")
    assert news == [("chat.pins", {"pinned_messages": []})]


async def test_visitors_never_get_the_teams_own_news(
    chat: Message, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Session:
        async def __aenter__(self) -> AsyncSession:
            return db_session

        async def __aexit__(self, *_: object) -> None:
            return None

    sent: list[str] = []

    class Socket:
        query_params = QueryParams(token="t")
        headers: dict[str, str] = {}

        async def accept(self) -> None: ...

        async def send_text(self, text: str) -> None:
            sent.append(text)

        async def send_json(self, data: Any) -> None:
            sent.append(json.dumps(data))

    async def relay(_socket: Any, _channel: str, forward: Any, _also: Any = None) -> None:
        for kind in ("note.updated", "note.mention", "chat.tags", "chat.pins", "chat.stars"):
            await forward({"type": kind, "subscriber_id": SID, "data": {"text": "private"}})
        assert sent == []
        await forward({"type": "message.created", "subscriber_id": SID,
                       "data": {"role": "bot", "text": "hello", "created_at_ms": 1}})

    visitor = SimpleNamespace(project_id=chat.project_id, visitor_id="ana")
    monkeypatch.setattr(widget, "verify_widget_token", lambda _token: visitor)
    monkeypatch.setattr(widget, "origin_allowed", lambda *_: True)
    monkeypatch.setattr(widget, "AsyncSessionLocal", Session)
    monkeypatch.setattr(widget, "relay_channel", relay)
    await widget.widget_socket(Socket())  # type: ignore[arg-type]
    assert len(sent) == 1 and "hello" in sent[0]  # the line itself works


async def test_a_quoted_reply_tried_again_is_sent_once(
    api_client: AsyncClient, db_session: AsyncSession, chat: Message
) -> None:
    body = {"text": "yes", "reply_to_id": chat.id, "client_id": "a1b2c3d4e5f6a1b2c3d4e5f6"}
    for _ in range(2):
        assert (await api_client.post(f"{CHAT}/reply", json=body)).status_code == 200
    replies = (
        await db_session.scalars(select(Message).where(Message.role == "agent"))
    ).all()
    assert [m.text for m in replies] == ["yes"]
    shown = (await api_client.get(CHAT)).json()["messages"][-1]
    assert shown["reply_to"]["id"] == chat.id
