"""What the Inbox stress test broke: notes that vanished, tags that couldn't be removed, texts
without a limit, a new customer hidden behind old chats, and live events worked out per tab."""

import json
from typing import Any

import fakeredis.aioredis
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import inbox as inbox_routes
from app.core.config import get_settings
from app.core.realtime import LiveEvent
from app.models.inbox_team import InboxTeam
from app.models.lead import Lead, LeadTag
from app.models.message import Message
from app.models.notification import Notification
from app.models.project import Project
from app.models.team import ProjectMember, TeamUser
from app.services import chat_routing, conversations, ticket_ai
from app.services.conversations import MAX_AUTO_NOTES, keep_notes
from app.services.tickets import mark_online

NOW = 10_000_000_000
T = "/api/inbox/threads/web:1"


@pytest.fixture
async def shop(api_client: AsyncClient, db_session: AsyncSession) -> Project:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.commit()
    db_session.add(Lead(project_id=project.id, subscriber_id="web:1", channel="web"))
    await db_session.commit()
    s = get_settings()
    api_client.headers["X-Project-Id"] = str(project.id)
    done = await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    assert done.status_code == 200
    return project


def test_only_lines_from_the_app_make_room() -> None:
    lines = [{"id": f"s{i}", "kind": "system", "text": "Assigned"} for i in range(150)]
    rules = [{"id": f"r{i}", "author": "Rule · VIP", "text": "x"} for i in range(5)]
    mine = [{"id": f"m{i}", "author": "Ravi", "text": "x"} for i in range(120)]
    kept = [n["id"] for n in keep_notes([*lines, *rules, *mine])]
    assert [i for i in kept if i.startswith("m")] == [f"m{i}" for i in range(120)]
    assert kept[:MAX_AUTO_NOTES] == [f"s{i}" for i in range(MAX_AUTO_NOTES)]  # the newest ones
    assert len(kept) == MAX_AUTO_NOTES + 120


async def test_a_note_survives_many_handovers_and_names_the_admin(
    api_client: AsyncClient, shop: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conversations, "MAX_AUTO_NOTES", 3)
    note = await api_client.post(f"{T}/notes", json={"text": "Knows the owner"})
    assert note.json()["author"] == "Admin"  # visitors see "Team", the team doesn't
    admin = get_settings().ADMIN_USERNAME
    for who in (admin, "", admin, "", admin, ""):
        assert (await api_client.patch(T, json={"assigned_to": who})).status_code == 200
    notes = (await api_client.get(T)).json()["lead"]["notes"]
    assert [n["text"] for n in notes if n.get("kind") != "system"] == ["Knows the owner"]
    lines = [n["text"] for n in notes if n.get("kind") == "system"]
    assert len(lines) == 3 and "Assigned to Admin" in lines


async def test_too_many_notes_is_said_not_hidden(
    api_client: AsyncClient, shop: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inbox_routes, "MAX_NOTES", 2)
    codes = [
        (await api_client.post(f"{T}/notes", json={"text": f"n{i}"})).status_code for i in range(3)
    ]
    assert codes == [200, 200, 400]
    assert len((await api_client.get(T)).json()["lead"]["notes"]) == 2


@pytest.mark.parametrize("tag", ["a/b", "..", "50% off?", "#1"])
async def test_any_tag_can_be_removed(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project, tag: str
) -> None:
    for name in (tag, "stays"):
        await api_client.post(f"{T}/tags", json={"tag": name})
    gone = await api_client.delete(f"{T}/tags", params={"tag": tag})
    assert gone.status_code == 200
    assert (await db_session.scalars(select(LeadTag.tag))).all() == ["stays"]


@pytest.mark.parametrize(
    ("how", "path", "body"),
    [
        ("POST", "/reply", {"text": "x" * (inbox_routes.MAX_REPLY_CHARS + 1)}),
        ("POST", "/notes", {"text": "x" * (inbox_routes.MAX_NOTE_CHARS + 1)}),
        ("PATCH", "", {"phone": "9" * (inbox_routes.MAX_PHONE_CHARS + 1)}),
        ("POST", "/reply", {"attachment_url": "javascript:alert(1)", "attachment_type": "file"}),
    ],
)
async def test_nothing_endless_or_dangerous_is_saved(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project,
    how: str, path: str, body: dict[str, Any],
) -> None:
    refused = await api_client.request(how, T + path, json=body)
    assert refused.status_code == 400 and refused.json()["detail"]
    assert (await db_session.scalars(select(Message))).all() == []


async def test_merging_too_many_chats_is_refused(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inbox_routes, "MAX_MERGED", 2)
    for i in range(2, 5):
        db_session.add(Lead(project_id=shop.id, subscriber_id=f"web:{i}", channel="web"))
    await db_session.commit()
    codes = [
        (await api_client.post(f"{T}/merge", json={"from_subscriber_id": f"web:{i}"})).status_code
        for i in range(2, 5)
    ]
    assert codes == [200, 200, 400]
    assert len((await api_client.get(T)).json()["lead"]["merged_from"]) == 2


async def test_a_view_can_have_every_channel_but_needs_a_name(
    api_client: AsyncClient, shop: Project
) -> None:
    every = ["web", "instagram", "email", "whatsapp", "telegram"]
    made = await api_client.post(
        "/api/inbox/views", json={"name": "All of them", "filters": {"channels": every}}
    )
    assert made.status_code == 201
    assert (await api_client.post("/api/inbox/views", json={"name": "   "})).status_code == 422


async def test_a_new_customer_isnt_hidden_behind_old_open_chats(
    db_session: AsyncSession, fake_redis: fakeredis.aioredis.FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat_routing, "MAX_CHATS_PER_RUN", 2)
    shop = Project(name="Shop", ticket_settings={
        "auto_assign": True, "overdue_alert": True, "reply_target_min": 5,
    })
    db_session.add(shop)
    await db_session.flush()
    alice = TeamUser(username="alice", display_name="Alice", password_hash="x")
    db_session.add(alice)
    await db_session.flush()
    db_session.add(ProjectMember(user_id=alice.id, project_id=shop.id))
    await mark_online(shop.id, "alice|conn")
    empty = InboxTeam(project_id=shop.id, name="Empty", members=[], created_at_ms=NOW)
    db_session.add(empty)
    await db_session.flush()

    def chat(sid: str, at: int, waiting: bool = True, **meta: Any) -> None:
        db_session.add(Lead(project_id=shop.id, subscriber_id=sid, channel="web",
                            last_inbound_at=at, needs_human=waiting, metadata_json=meta))
        db_session.add(Message(project_id=shop.id, subscriber_id=sid, role="lead", text="hi",
                               created_at_ms=at))

    for i in range(5):
        chat(f"web:bot{i}", i, waiting=False)  # the bot answers these
        chat(f"web:late{i}", 10 + i, assigned_to="alice")  # only an alert to send
        chat(f"web:team{i}", 20 + i, team_id=empty.id, overdue_alerted=20 + i)  # nobody can
    chat("web:new", NOW - 60_000)
    await db_session.commit()

    got = await chat_routing.route_project(db_session, shop, NOW)
    assert got == {"assigned": 1, "alerted": 1}
    new = await db_session.get(Lead, (shop.id, "web:new"))
    assert new is not None and new.metadata_json["assigned_to"] == "alice"
    alerts = await db_session.scalars(
        select(Notification.subscriber_id).where(Notification.kind == "overdue")
    )
    assert alerts.all() == ["web:late0"]  # then the one waiting longest


async def test_replies_at_the_same_time_dont_block_each_other(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full row lock also waits for whoever just added a message to this chat (Postgres)."""
    seen: list[Any] = []

    async def refresh(lead: Lead, with_for_update: Any = None) -> None:
        seen.append(with_for_update)

    monkeypatch.setattr(db_session, "refresh", refresh)
    await conversations.lock_lead(db_session, Lead(project_id=1, subscriber_id="web:1"))
    sql = str(select(Lead.stage).with_for_update(**seen[0]).compile(dialect=postgresql.dialect()))
    assert "FOR NO KEY UPDATE" in sql


async def test_a_live_event_is_worked_out_once_for_every_tab() -> None:
    event = LiveEvent(json.dumps({"event": "message.created"}))
    calls = 0

    async def work() -> set[str]:
        nonlocal calls
        calls += 1
        return {"bob"}

    assert [await event.once(work) for _ in range(50)] == [{"bob"}] * 50
    assert calls == 1 and json.loads(event.raw) == event


async def test_ai_reads_the_chats_merged_into_this_one(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The summary and the suggested reply left out what the customer wrote in the other chat."""
    db_session.add(Lead(project_id=shop.id, subscriber_id="web:2", channel="web"))
    await db_session.flush()
    # The other chat was saved first, but its message is the newer one.
    for sid, text, at in (("web:2", "The payment failed", 20), ("web:1", "Where is my order", 10)):
        db_session.add(Message(project_id=shop.id, subscriber_id=sid, role="lead", text=text,
                               created_at_ms=at))
        await db_session.commit()
    assert (
        await api_client.post(f"{T}/merge", json={"from_subscriber_id": "web:2"})
    ).status_code == 200

    sent: list[str] = []

    async def fake_ai(**kwargs: Any) -> str:
        sent.append(kwargs["conversation_history"][0]["text"])
        return '{"problem": "p", "done": "d", "waiting": "w"}'

    monkeypatch.setattr("app.services.chat_summary.generate_ai_reply", fake_ai)
    monkeypatch.setattr(get_settings(), "GEMINI_API_KEY", "test-key")
    assert (await api_client.post(f"{T}/summary")).json()["status"] == "ok"
    said = [line for line in sent[0].splitlines() if line.startswith("Customer:")]
    assert said == ["Customer: Where is my order", "Customer: The payment failed"]

    asked = await ticket_ai.suggest_reply(db_session, shop, "web:1")
    assert asked == {"status": "no_knowledge", "question": "The payment failed"}
