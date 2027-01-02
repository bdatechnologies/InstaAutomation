"""Website chat: nothing lost or shown twice, unread replies stay unread, honest preview."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import widget
from app.core import realtime
from app.core.redis import inbox_lead_channel, publish_inbox_event
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project

SITE = "https://shop.example.com"


@pytest.fixture
async def project(db_session: AsyncSession, api_client: AsyncClient) -> Project:
    pool = MagicMock()
    pool.enqueue_job = AsyncMock()
    transport: Any = api_client._transport
    transport.app.state.arq = pool
    row = Project(name="Shop", widget_key="fixkey", widget_origins=[SITE], widget_settings={})
    db_session.add(row)
    await db_session.commit()
    return row


async def _call(client: AsyncClient, path: str, **body: Any) -> dict[str, Any]:
    r = await client.post(f"/api/widget/{path}", json=body, headers={"Origin": SITE})
    assert r.status_code == 200, r.text
    return dict(r.json())


async def test_the_bots_answer_stays_unread_until_it_is_seen(
    api_client: AsyncClient, project: Project, db_session: AsyncSession
) -> None:
    chat = await _call(api_client, "fixkey/session")
    await _call(api_client, "messages", token=chat["token"], text="Hello?")
    mine = await db_session.scalar(select(Message).where(Message.role == "lead"))
    assert mine is not None
    # The bot's answer is saved with the time of the question.
    at = mine.created_at_ms
    db_session.add(
        Message(
            project_id=project.id, subscriber_id=mine.subscriber_id,
            role="bot", text="Hi!", created_at_ms=at,
        )
    )
    await db_session.commit()
    chats = (await _call(api_client, "unread", tokens=[chat["token"]]))["chats"]
    assert [m["text"] for m in chats[0]["replies"]] == ["Hi!"]
    assert (await _call(api_client, "fixkey/session", token=chat["token"]))["seen_at_ms"] < at
    await _call(api_client, "seen", token=chat["token"], at_ms=at)
    chats = (await _call(api_client, "unread", tokens=[chat["token"]]))["chats"]
    assert [m["text"] for c in chats for m in c["replies"]] == []


async def test_a_message_sent_again_is_kept_once_and_says_when_it_arrived(
    api_client: AsyncClient, project: Project, db_session: AsyncSession, fake_redis: Any
) -> None:
    chat = await _call(api_client, "fixkey/session")
    body = {"token": chat["token"], "text": "Only once", "client_id": "m1"}
    first = await _call(api_client, "messages", **body)
    again = await _call(api_client, "messages", **body)
    rows = (await db_session.scalars(select(Message).where(Message.role == "lead"))).all()
    assert [m.text for m in rows] == ["Only once"]
    assert first["at_ms"] == again["at_ms"] == rows[0].created_at_ms
    # Retry can be pressed long after the message was written.
    assert await fake_redis.ttl(widget._sent_key(chat["visitor_id"], "m1")) > 3600


class Browser:
    """A visitor's page on the live line."""

    def __init__(self, token: str, also: str = "", asks: bool = True) -> None:
        self.query_params = MagicMock()
        self.query_params.get = {"token": token, "tabs": "1" if asks else ""}.get
        self.query_params.getlist = lambda name: [also] if also else []
        self.headers = {"origin": SITE}
        self.got: list[dict[str, Any]] = []
        self.gone = asyncio.Event()

    async def accept(self) -> None:
        pass

    async def send_json(self, frame: dict[str, Any]) -> None:
        self.got.append(frame)

    async def receive(self) -> dict[str, str]:
        await self.gone.wait()
        return {"type": "websocket.disconnect"}


async def test_the_visitors_pages_get_their_messages_and_nothing_internal(
    api_client: AsyncClient,
    project: Project,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _db() -> Any:
        yield db_session

    monkeypatch.setattr(widget, "AsyncSessionLocal", _db)
    chat, other = [await _call(api_client, "fixkey/session") for _ in range(2)]
    page = Browser(chat["token"], also=other["token"])
    line = asyncio.create_task(widget.widget_socket(page))  # type: ignore[arg-type]
    # Opened before the last update: it would show what the visitor wrote a second time.
    old = Browser(chat["token"], asks=False)
    old_line = asyncio.create_task(widget.widget_socket(old))  # type: ignore[arg-type]
    who, away = f"web:{chat['visitor_id']}", f"web:{other['visitor_id']}"
    channels = {inbox_lead_channel(project.id, w) for w in (who, away)}
    for _ in range(200):
        if realtime._hub is not None and channels <= set(realtime._hub._listeners):
            break
        await asyncio.sleep(0.01)

    secret = {"text": "SECRET", "note": "SECRET", "tags": ["SECRET"], "by": "asha"}
    for sub in (who, away):
        for kind in (
            "note.created", "note.updated", "note.mention", "tags.changed", "pin.changed",
            "star.changed", "conversation.fields", "message.starred", "something.new",
        ):
            await publish_inbox_event(project.id, sub, kind, {"role": "agent", **secret})
        await publish_inbox_event(project.id, sub, "lead.updated", secret)
        # A note saved as a message, and the visitor's own words without a page that sent them.
        await publish_inbox_event(project.id, sub, "message.created", {"role": "note", **secret})
        await publish_inbox_event(project.id, sub, "message.created", {"role": "lead", **secret})
    await _call(api_client, "messages", token=other["token"], text="In the other chat", client_id="m1")
    await _call(api_client, "messages", token=chat["token"], text="From my other tab", client_id="m2")
    for _ in range(200):
        if any(f.get("role") for f in page.got):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    page.gone.set()
    old.gone.set()
    await asyncio.wait_for(asyncio.gather(line, old_line), 5)
    await realtime.close_hub()

    assert "SECRET" not in str(page.got) and "asha" not in str(page.got)
    assert [(f["role"], f["text"], f["client_id"]) for f in page.got if f.get("role")] == [
        ("lead", "From my other tab", "m2")
    ]
    assert not [f for f in old.got if f.get("role")]


async def test_an_emptied_field_shows_the_default_in_the_preview(api_client: AsyncClient) -> None:
    page = await api_client.get(
        "/widget/test",
        params={
            "key": "fixkey", "home_headline": "", "header_color": " ", "greeting": "",
            "home_links": "", "privacy_url": "", "title": "",
        },
    )
    for shown in ("home-headline=''", "header-color=''", "home-links=''", "privacy-url=''"):
        assert f"data-{shown}" in page.text
    assert "data-greeting='Hi! How can we help you today?'" in page.text
    # Not sent, or without a default the page knows: what is saved stays.
    assert "data-home-subtitle" not in page.text and "data-title" not in page.text


@pytest.mark.parametrize("worker", ["gone", "failing"])
async def test_when_the_bot_cant_be_asked_a_person_is(
    api_client: AsyncClient, project: Project, db_session: AsyncSession, worker: str
) -> None:
    transport: Any = api_client._transport
    state = transport.app.state
    if worker == "gone":
        state.arq = None
    else:
        state.arq.enqueue_job.side_effect = ConnectionError("no Redis")
    chat = await _call(api_client, "fixkey/session")
    sent = await _call(api_client, "messages", token=chat["token"], text="Hello?")
    lead = await db_session.scalar(select(Lead).where(Lead.project_id == project.id))
    assert lead is not None and lead.needs_human
    assert sent["status"] == "sent" and sent["bot"] == "off"  # no dots: nobody is typing
