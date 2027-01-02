"""What a teammate hears live and is offered: the same chats as on their pages."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import SESSION_COOKIE_NAME
from app.api.routes import inbox
from app.core.realtime import close_hub
from app.core.redis import publish_inbox_event
from app.models.inbox_read import InboxRead
from app.models.lead import Lead
from app.models.message import Message
from tests.test_chat_access import PW, _admin, _login, _setup


class FakeSocket:
    def __init__(self, cookie: str, project_id: int) -> None:
        self.headers = {"origin": "https://test", "host": "test"}
        self.cookies = {SESSION_COOKIE_NAME: cookie}
        self.query_params = {"project_id": str(project_id)}
        self.sent: list[dict[str, Any]] = []
        self.gone = asyncio.Event()

    async def accept(self) -> None: ...

    async def close(self, code: int = 1000) -> None:
        self.gone.set()

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def receive(self) -> dict[str, str]:
        await self.gone.wait()
        return {"type": "websocket.disconnect"}

    async def has(self, kind: str) -> dict[str, Any]:
        for _ in range(100):
            for event in self.sent:
                if event["type"] == kind:
                    return event
            await asyncio.sleep(0.02)
        raise AssertionError(f"no {kind} in {self.sent}")


@contextlib.asynccontextmanager
async def _listening(
    monkeypatch: pytest.MonkeyPatch, db: AsyncSession, cookie: str, project_id: int
) -> AsyncIterator[FakeSocket]:
    monkeypatch.setattr(
        inbox, "AsyncSessionLocal", async_sessionmaker(bind=db.bind, expire_on_commit=False)
    )
    ws = FakeSocket(cookie, project_id)
    task = asyncio.create_task(inbox.inbox_websocket(ws))  # type: ignore[arg-type]
    await asyncio.sleep(0.3)
    try:
        yield ws
    finally:
        ws.gone.set()
        await asyncio.wait_for(task, 3)
        await close_hub()


def _cookie(client: AsyncClient) -> str:
    """The sign-in for another browser: signing in as someone else here doesn't end it."""
    cookie = str(client.cookies.get(SESSION_COOKIE_NAME))
    client.cookies.clear()
    return cookie


async def test_no_longer_an_admin(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their old sign-in says "admin", but only their teams' chats are live."""
    p, ids = await _setup(api_client, db_session)
    await api_client.patch(f"/api/team/{ids['tara']}", json={"is_admin": True})
    await _login(api_client, "tara")
    cookie = _cookie(api_client)
    await _admin(api_client)
    await api_client.patch(f"/api/team/{ids['tara']}", json={"is_admin": False})
    async with _listening(monkeypatch, db_session, cookie, p.id) as ws:
        secret = {"role": "bot", "text": "secret"}
        await publish_inbox_event(p.id, "web:none", "message.created", secret)
        await publish_inbox_event(p.id, "web:billing", "message.created", {"role": "bot", "text": "ok"})
        await ws.has("message.created")
    assert [e["subscriber_id"] for e in ws.sent] == ["web:billing"]


async def test_a_chat_that_moves_away_and_news_without_a_chat(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, _ = await _setup(api_client, db_session)
    body = {"subscriber_id": "web:delivery", "subject": "x"}
    ticket = (await api_client.post("/api/tickets", json=body)).json()["id"]
    await _login(api_client, "tara")
    cookie = _cookie(api_client)
    async with _listening(monkeypatch, db_session, cookie, p.id) as ws:
        await _admin(api_client)
        teams = {t["name"]: t["id"] for t in (await api_client.get("/api/inbox/teams")).json()}
        url = "/api/inbox/threads/web:billing"
        await api_client.patch(url, json={"team_id": teams["Delivery"]})
        # Only that it changed, not what it is now.
        moved = await ws.has("lead.updated")
        assert moved == {"type": "lead.updated", "subscriber_id": "web:billing", "data": {}}
        # A ticket given to them, on a chat they can't open.
        await api_client.patch(f"/api/tickets/{ticket}", json={"assignee": "tara"})
        assert (await ws.has("ticket.updated"))["data"]["id"] == ticket
        await publish_inbox_event(p.id, "", "agent.away", {"username": "ravi", "away": True})
        await ws.has("agent.away")
        assert "message.created" not in [e["type"] for e in ws.sent]


async def test_everyone_on_the_list_can_be_given_work(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """An extra admin isn't a member of the project, but can be picked."""
    await _setup(api_client, db_session)
    asha = {"username": "asha", "display_name": "Asha", "password": PW, "is_admin": True}
    await api_client.post("/api/team", json={**asha, "project_ids": []})
    ticket = (
        await api_client.post("/api/tickets", json={"subscriber_id": "web:none", "subject": "x"})
    ).json()["id"]
    await _login(api_client, "ravi")
    assert "asha" in [u["username"] for u in (await api_client.get("/api/inbox/team")).json()]
    bulk = {"subscriber_ids": ["web:none"], "action": "assign", "assigned_to": "asha"}
    chat = "/api/inbox/threads/web:none"
    assert (await api_client.patch(chat, json={"assigned_to": "asha"})).status_code == 200
    assert (await api_client.post("/api/inbox/threads/bulk", json=bulk)).status_code == 200
    one = await api_client.patch(f"/api/tickets/{ticket}", json={"assignee": "asha"})
    many = await api_client.post("/api/tickets/bulk", json={"ids": [ticket], "assignee": "asha"})
    assert (one.status_code, many.status_code) == (200, 200)
    assert (await api_client.patch(chat, json={"assigned_to": "nobody"})).status_code == 400


async def test_search_finds_their_own_chats(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Many newer messages of other teams don't push theirs out."""
    p, _ = await _setup(api_client, db_session)
    db_session.add(Lead(project_id=p.id, subscriber_id="web:busy", channel="web", metadata_json={}))
    await db_session.commit()
    db_session.add_all(
        Message(
            project_id=p.id, subscriber_id="web:busy", role="lead", text="refund", created_at_ms=5000
        )
        for _ in range(320)
    )
    await db_session.commit()
    await _login(api_client, "tara")
    found = (await api_client.get("/api/inbox/search", params={"q": "refund"})).json()
    assert {r["subscriber_id"] for r in found} == {"web:billing", "web:mine"}


async def test_linked_ticket_of_a_hidden_chat(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _setup(api_client, db_session)
    body = {"subscriber_id": "web:delivery", "subject": "Private"}
    ticket = (await api_client.post("/api/tickets", json=body)).json()["id"]
    url = "/api/inbox/threads/web:billing"
    assert (await api_client.post(f"{url}/ticket-links", json={"ticket_id": ticket})).status_code == 200
    assert len((await api_client.get(url)).json()["lead"]["linked_tickets"]) == 1
    await _login(api_client, "tara")
    assert (await api_client.get(url)).json()["lead"]["linked_tickets"] == []


async def test_a_new_account_starts_clean(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """The same username again: not the old person's private views and read marks."""
    p, ids = await _setup(api_client, db_session)
    pid = p.id
    await _login(api_client, "tara")
    await api_client.post("/api/inbox/views", json={"name": "Mine", "filters": {"status": "open"}})
    assert len((await api_client.get("/api/inbox/views")).json()) == 1
    db_session.add(
        InboxRead(project_id=pid, subscriber_id="web:billing", username="tara", read_at_ms=9)
    )
    await db_session.commit()
    await _admin(api_client)
    await api_client.delete(f"/api/team/{ids['tara']}")
    db_session.expire_all()
    assert await db_session.get(InboxRead, (pid, "web:billing", "tara")) is None
    new = {"username": "tara", "display_name": "New", "password": PW, "project_ids": [pid]}
    assert (await api_client.post("/api/team", json=new)).status_code == 201
    await _login(api_client, "tara")
    assert (await api_client.get("/api/inbox/views")).json() == []
