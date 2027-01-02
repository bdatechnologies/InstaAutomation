"""Tickets that come back, and the numbers, downloads and clean-up around them."""

import time
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.lead import Lead, LeadTag
from app.models.message import Message
from app.models.project import Project
from app.models.ticket import Ticket, TicketEvent
from app.services import ticket_ai
from app.services import tickets as svc

NOW = int(time.time() * 1000)
MIN = 60_000
H = svc.HOUR_MS
DAY = svc.DAY_MS


@pytest.fixture
async def boss(api_client: AsyncClient, project: Project) -> AsyncClient:
    s = get_settings()
    await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    api_client.headers["X-Project-Id"] = str(project.id)
    return api_client


async def _person(db: AsyncSession, project: Project, sub: str = "web:a", **kw: Any) -> Lead:
    lead = Lead(project_id=project.id, subscriber_id=sub, channel="web", **kw)
    db.add(lead)
    await db.commit()
    return lead


async def _ticket(
    db: AsyncSession, project: Project, sub: str = "web:a", at: int = NOW, **kw: Any
) -> Ticket:
    ticket = Ticket(
        project_id=project.id, subscriber_id=sub, subject="Help", source="agent", channel="web",
        due_at_ms=at + DAY, created_at_ms=at, updated_at_ms=at, **kw,
    )
    db.add(ticket)
    await db.commit()
    return ticket


@pytest.mark.parametrize("status", ["open", "pending"])
async def test_a_message_goes_to_the_active_ticket_not_the_newest(
    db_session: AsyncSession, project: Project, boss: AsyncClient, status: str
) -> None:
    lead = await _person(db_session, project)
    ids = []
    for _ in range(2):
        ticket = await svc.create_ticket(
            db_session, project, lead, subject="Help", source="agent", actor="agent:a", at_ms=NOW
        )
        ids.append(ticket.id)
        done = await boss.patch(f"/api/tickets/{ticket.id}", json={"status": "resolved"})
        assert done.status_code == 200
    # A teammate takes up the older one again, then the customer writes.
    for step in ("open", status):
        changed = await boss.patch(f"/api/tickets/{ids[0]}", json={"status": step})
        assert changed.status_code == 200
    await svc.on_customer_message(db_session, project.id, "web:a", NOW)
    await db_session.commit()
    rows = await db_session.execute(select(Ticket.status).order_by(Ticket.id))
    assert rows.scalars().all() == ["open", "resolved"]


async def test_a_teammate_reopening_starts_the_promise_again(
    db_session: AsyncSession, project: Project, boss: AsyncClient
) -> None:
    await _person(db_session, project)
    ticket = await _ticket(
        db_session, project, at=NOW - 3 * DAY, status="resolved",
        first_response_at_ms=NOW - 3 * DAY + H, resolved_at_ms=NOW - 2 * DAY,
    )
    path = f"/api/tickets/{ticket.id}"
    now = (await boss.patch(path, json={"status": "open"})).json()
    assert now["due_at_ms"] >= NOW + DAY and now["first_response_at_ms"] is None
    said = (await db_session.scalars(select(Message.text))).all()
    assert any("reply within 24 hours" in (text or "") for text in said)
    # Its first reply stays in the history.
    events = (await boss.get(path)).json()["events"]
    again = next(e for e in events if e["kind"] == "status")
    assert again["data"]["first_reply_at_ms"] == NOW - 3 * DAY + H
    # Open and waiting on the customer are both active: nothing starts again between them.
    due = now["due_at_ms"]
    for step in ("pending", "open"):
        now = (await boss.patch(path, json={"status": step})).json()
    assert now["due_at_ms"] == due


async def test_the_report_after_a_ticket_was_reopened(
    db_session: AsyncSession, project: Project
) -> None:
    await _person(db_session, project)
    start = NOW - 5 * DAY
    ticket = await _ticket(db_session, project, at=start)
    await svc.on_agent_reply(db_session, project.id, "web:a", start + 5 * MIN)
    await svc.set_status(db_session, ticket, "resolved", "agent:a", start + H)
    await svc.set_rating(db_session, ticket, 2, None, start + 2 * H)
    back = start + 2 * DAY
    await svc.on_customer_message(db_session, project.id, "web:a", back)
    await svc.on_agent_reply(db_session, project.id, "web:a", back + 7 * MIN)
    await db_session.commit()
    report = await ticket_ai.ticket_report(db_session, project, NOW)
    assert report["avg_first_reply_ms"] == 5 * MIN  # not the reply after it was reopened
    assert (report["avg_rating"], report["ratings"]) == (2.0, 1)
    reopened = await db_session.scalar(select(TicketEvent).where(TicketEvent.kind == "reopened"))
    assert reopened is not None and reopened.data == {"first_reply_at_ms": start + 5 * MIN}

    # Reopened before that was kept: what is left isn't its first reply, so it isn't counted.
    reopened.data = {}
    await db_session.commit()
    report = await ticket_ai.ticket_report(db_session, project, NOW)
    assert report["avg_first_reply_ms"] is None

    # Rated again: one rating a ticket, the latest.
    await svc.set_status(db_session, ticket, "resolved", "agent:a", NOW - H)
    await svc.set_rating(db_session, ticket, 5, None, NOW - H)
    report = await ticket_ai.ticket_report(db_session, project, NOW)
    assert (report["avg_rating"], report["ratings"]) == (5.0, 1)


async def test_ratings_count_when_they_were_given(
    db_session: AsyncSession, project: Project, boss: AsyncClient
) -> None:
    await _person(db_session, project)
    long_ago = NOW - 40 * DAY
    ticket = await _ticket(db_session, project, at=long_ago, status="resolved",
                           resolved_at_ms=long_ago)
    await svc.set_rating(db_session, ticket, 1, None, long_ago)
    # Reopened and worked on today: the rating is still 40 days old.
    await svc.set_status(db_session, ticket, "open", "agent:a", NOW)
    assert (await ticket_ai.ticket_report(db_session, project, NOW))["ratings"] == 0
    assert (await boss.get("/api/reports?days=7")).json()["csat"]["count"] == 0
    csat = (await boss.get("/api/reports?days=90")).json()["csat"]
    assert (csat["count"], csat["recent"][0]["at_ms"]) == (1, long_ago)


async def test_ticket_answers_follow_the_team_and_skip_test_chats(
    db_session: AsyncSession, project: Project, boss: AsyncClient
) -> None:
    project.custom_fields = [
        {"id": "o", "label": "Late", "type": "yesno", "options": [], "applies_to": "ticket"}
    ]
    team = (await boss.post("/api/inbox/teams", json={"name": "Billing"})).json()["id"]
    await _person(db_session, project, "web:a", metadata_json={"team_id": team})
    await _person(db_session, project, "web:b")
    await _person(db_session, project, "web:t", is_test=True)
    for sub in ("web:a", "web:b", "web:t"):
        await _ticket(db_session, project, sub, fields={"o": True})
    for asked, total in (("", 2), (f"&team={team}", 1), ("&team=none", 1)):
        field = (await boss.get(f"/api/reports?days=7{asked}")).json()["fields"][0]
        assert (field["total"], field["filled"]) == (total, total), asked


async def test_a_transcript_has_the_whole_merged_chat_in_order(
    db_session: AsyncSession, project: Project, boss: AsyncClient
) -> None:
    await _person(db_session, project, "web:a", first_name="Asha",
                  metadata_json={"merged_from": ["web:b", "web:c"]})
    await _person(db_session, project, "web:b", first_name="Bela")
    await _person(db_session, project, "web:c")
    # Saved in another order than they were written.
    for sub, text, at in (("web:a", "third", 3), ("web:b", "first", 1), ("web:c", "second", 2)):
        db_session.add(Message(project_id=project.id, subscriber_id=sub, role="lead", text=text,
                               created_at_ms=NOW + at))
    db_session.add(Message(
        project_id=project.id, subscriber_id="web:a", role="agent", author="Udo",
        attachments=[{"type": "image", "payload": {"url": "https://x.test/a.png"}}],
        created_at_ms=NOW + 4,
    ))
    db_session.add_all(
        Message(project_id=project.id, subscriber_id="web:a", role="bot", text=f"m{n}",
                created_at_ms=NOW + 10 + n)
        for n in range(5_100)
    )
    await db_session.commit()
    text = (await boss.get("/api/exports/transcript/web:a.txt")).text
    said = [line.split("] ", 1)[1] for line in text.splitlines() if line.startswith("[")]
    assert said[:4] == [
        "Bela: first", "Asha: second", "Asha: third", "Udo: [image] https://x.test/a.png",
    ]
    assert (len(said), said[-1]) == (5_104, "Bot: m5099")


async def test_a_tag_shows_the_name_of_your_own_view(
    db_session: AsyncSession, project: Project, boss: AsyncClient
) -> None:
    await _person(db_session, project)
    db_session.add(LeadTag(project_id=project.id, subscriber_id="web:a", tag="vip"))
    await db_session.commit()
    view = {"name": "My VIPs", "filters": {"tags": ["vip"]}, "shared": False}
    assert (await boss.post("/api/inbox/views", json=view)).status_code < 300
    assert (await boss.get("/api/tags")).json()[0]["used"] == [{"kind": "view", "name": "My VIPs"}]
