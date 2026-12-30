"""Contacts and tickets: several people on the same one, odd searches, and years of contacts."""

import csv
import io
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import analytics
from app.models.lead import Lead, LeadTag
from app.models.project import Project
from app.models.ticket import Ticket, TicketEvent
from app.services import ticket_ai
from app.services import tickets as svc
from app.services.bot import ticket_flow
from app.services.conversations import ContactGone, give_tag, lock_lead
from tests.test_flow_history import _login

DAY = 86_400_000
NOW = int(time.time() * 1000)


@pytest.fixture
async def boss(api_client: AsyncClient, project: Project) -> AsyncClient:
    await _login(api_client, project)
    return api_client


async def _person(db: AsyncSession, project: Project, sid: str, **kw: Any) -> Lead:
    lead = Lead(project_id=project.id, subscriber_id=sid, **{"channel": "web", **kw})
    db.add(lead)
    await db.commit()
    return lead


async def _ticket(db: AsyncSession, project: Project, sid: str, **kw: Any) -> Ticket:
    given = {
        "subject": "Help", "status": "open", "source": "customer", "channel": "web",
        "due_at_ms": NOW + DAY, "created_at_ms": NOW, "updated_at_ms": NOW, **kw,
    }  # fmt: skip
    ticket = Ticket(project_id=project.id, subscriber_id=sid, **given)
    db.add(ticket)
    await db.commit()
    return ticket


async def _elsewhere(db: AsyncSession, ticket: Ticket, **values: Any) -> None:
    """A teammate changes the ticket: this session's copy still says what it said before."""
    await db.execute(
        update(Ticket)
        .where(Ticket.id == ticket.id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )


# --- two people, one ticket ----------------------------------------------------------------------


async def test_the_second_one_to_resolve_changes_and_says_nothing(
    db_session: AsyncSession, project: Project
) -> None:
    await _person(db_session, project, "web:a")
    ticket = await _ticket(db_session, project, "web:a")
    await _elsewhere(db_session, ticket, status="resolved", resolved_at_ms=NOW)
    assert await svc.set_status(db_session, ticket, "resolved", "agent:b", NOW + 5) is None
    events = (await db_session.scalars(select(TicketEvent.kind))).all()
    assert "status" not in events and ticket.resolved_at_ms == NOW


async def test_different_fields_filled_in_together_are_all_kept(
    db_session: AsyncSession, project: Project
) -> None:
    fields = [{"id": i, "label": i, "type": "text", "applies_to": "ticket"} for i in ("one", "two")]
    await _person(db_session, project, "web:a")
    ticket = await _ticket(db_session, project, "web:a")
    await _elsewhere(db_session, ticket, fields={"one": "theirs"})
    await svc.update_fields(
        db_session, ticket, "agent:b", NOW, values={"two": "mine"}, definitions=fields
    )
    assert ticket.fields == {"one": "theirs", "two": "mine"}


async def test_a_ticket_deleted_meanwhile_is_not_a_crash(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _person(db_session, project, "web:a")
    ticket = await _ticket(db_session, project, "web:a")
    ticket_id = ticket.id
    gone = AsyncMock(side_effect=svc.TicketGone("TKT-1"))
    with patch.object(svc, "lock_ticket", gone):
        for body in ({"status": "resolved"}, {"category": "refund"}):
            r = await boss.patch(f"/api/tickets/{ticket_id}", json=body)
            assert r.status_code == 404 and "deleted" in r.json()["detail"]
        r = await boss.post(f"/api/tickets/{ticket_id}/notes", json={"text": "hi"})
        assert r.status_code == 404
        r = await boss.post("/api/tickets/bulk", json={"ids": [ticket_id], "status": "resolved"})
        assert r.status_code == 200 and r.json()["updated"] == 0


async def test_lock_ticket_notices_a_deleted_ticket_and_lock_lead_a_deleted_contact(
    db_session: AsyncSession, project: Project
) -> None:
    lead = await _person(db_session, project, "web:a")
    ticket = await _ticket(db_session, project, "web:a")
    keep = {"synchronize_session": False}
    await db_session.execute(delete(Ticket).execution_options(**keep))
    with pytest.raises(svc.TicketGone):
        await svc.lock_ticket(db_session, ticket)
    await db_session.execute(delete(Lead).execution_options(**keep))
    with pytest.raises(ContactGone):
        await lock_lead(db_session, lead)


async def test_a_refused_change_saves_nothing(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    project.custom_fields = [{"id": "o", "label": "Order", "type": "text", "applies_to": "ticket"}]
    await _person(db_session, project, "web:a")
    ticket = await _ticket(db_session, project, "web:a")
    ticket_id = ticket.id
    for wrong in ({"category": "nonsense"}, {"status": "nonsense"}, {"fields": {"nope": 1}}):
        body = {"fields": {"o": "1"}, "category": "refund", **wrong}
        assert (await boss.patch(f"/api/tickets/{ticket_id}", json=body)).status_code == 400
        db_session.expire_all()
        now = (await boss.get(f"/api/tickets/{ticket_id}")).json()
        assert (now["fields"], now["category"], now["status"]) == ({}, "other", "open")


async def test_reopening_twice_counts_once(db_session: AsyncSession, project: Project) -> None:
    lead = await _person(db_session, project, "web:a")
    ticket = await _ticket(db_session, project, "web:a", status="resolved", resolved_at_ms=NOW)
    for _ in range(2):
        await ticket_flow.reopen_by_customer(
            db_session, project, lead, svc.display_id(ticket), NOW + 9
        )
    assert (ticket.status, ticket.reopened_count) == ("open", 1)


async def test_an_old_ticket_stays_closed_while_a_newer_one_is_open(
    db_session: AsyncSession, project: Project
) -> None:
    lead = await _person(db_session, project, "web:a")
    old = await _ticket(db_session, project, "web:a", status="resolved", resolved_at_ms=NOW)
    await _ticket(db_session, project, "web:a")
    with pytest.raises(ticket_flow.TicketFormError, match="already open"):
        await ticket_flow.reopen_by_customer(db_session, project, lead, svc.display_id(old), NOW)
    assert old.reopened_count == 0


async def test_a_ticket_reopened_just_now_is_not_closed_for_being_old(
    db_session: AsyncSession, project: Project
) -> None:
    await _person(db_session, project, "web:a")
    long_ago = NOW - 9 * DAY
    ticket = await _ticket(
        db_session, project, "web:a", status="resolved", resolved_at_ms=long_ago
    )
    real = svc.lock_ticket

    async def reopened_first(db: AsyncSession, t: Ticket, **kw: Any) -> Lead | None:
        await _elsewhere(db, t, status="open", resolved_at_ms=None)
        return await real(db, t, **kw)

    with patch.object(svc, "lock_ticket", reopened_first):
        assert await svc.close_resolved(db_session, NOW) == 0
    assert ticket.status == "open"


async def test_the_same_tag_twice_is_fine(db_session: AsyncSession, project: Project) -> None:
    await _person(db_session, project, "web:a")
    for _ in range(2):
        await give_tag(db_session, project.id, "web:a", "vip")
    assert len((await db_session.scalars(select(LeadTag.tag))).all()) == 1


# --- finding things ------------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["²", "٣", "TKT-99999999999999999999", "#", "@", "\\", "%", "_", "'"])
async def test_odd_searches_find_nothing_and_never_crash(
    boss: AsyncClient, db_session: AsyncSession, project: Project, q: str
) -> None:
    await _person(db_session, project, "web:a", first_name="Asha", username="asha")
    await _ticket(db_session, project, "web:a")
    for url in ("/api/tickets", "/api/tickets/counts"):
        r = await boss.get(url, params={"q": q})
        assert r.status_code == 200
        assert (len(r.json()) if url == "/api/tickets" else r.json()["all"]) == 0
    listed = (await boss.get("/api/contacts", params={"q": q})).json()
    assert len(listed) == (1 if q == "@" else 0)  # "@" alone is the start of a @username


async def test_percent_and_underscore_mean_themselves(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _person(db_session, project, "web:a", first_name="50% off")
    await _person(db_session, project, "web:b", first_name="500 off", username="a_b")
    await _person(db_session, project, "web:c", username="axb")
    for q, who in (("50%", "web:a"), ("a_b", "web:b"), ("@a_b", "web:b")):
        listed = (await boss.get("/api/contacts", params={"q": q})).json()
        assert [c["subscriber_id"] for c in listed] == [who]
        sheet = await boss.get("/api/exports/contacts.csv", params={"q": q})
        assert len(list(csv.reader(io.StringIO(sheet.text)))) == 2  # the header and that person


async def test_counts_agree_with_the_list(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    for i, (status, who, late) in enumerate(
        [("open", None, True), ("open", "admin", False), ("pending", "x", True),
         ("resolved", None, False), ("closed", "admin", True)]
    ):  # fmt: skip
        await _person(db_session, project, f"web:{i}")
        due = NOW - DAY if late else NOW + DAY
        await _ticket(
            db_session, project, f"web:{i}", status=status, assignee=who, due_at_ms=due,
            subject="Refund me" if i % 2 else "Parcel",
        )
    for status in ("", "active", "open", "closed"):
        for folder in ({}, {"mine": "true"}, {"unassigned": "true"}, {"assignee": "x"}, {"team": "none"}):
            for more in ({}, {"q": "refund"}, {"overdue": "true"}):
                asked: dict[str, str] = {**({"status": status} if status else {}), **more}
                counts = (await boss.get("/api/tickets/counts", params={**asked, **folder})).json()
                listed = (await boss.get("/api/tickets", params=asked)).json()
                assert counts["all"] == len(listed)
                assert counts["unassigned"] == sum(t["assignee"] is None for t in listed)
                here = (await boss.get("/api/tickets", params={**asked, **folder})).json()
                every = {k: v for k, v in {**asked, **folder}.items() if k != "status"}
                any_status = (await boss.get("/api/tickets", params=every)).json()
                assert sum(counts["statuses"].values()) == len(any_status)
                late = await boss.get(
                    "/api/tickets", params={**asked, **folder, "overdue": "true"}
                )
                assert counts["overdue"] == len(late.json()) <= len(here)


# --- years of contacts ---------------------------------------------------------------------------


async def test_someone_old_who_writes_today_is_listed_and_filters_reach_everyone(
    boss: AsyncClient, db_session: AsyncSession, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    monkeypatch.setattr(analytics, "MAX_LISTED", 3)
    pid = project.id
    long_ago = datetime(2021, 5, 4, 12, tzinfo=UTC)
    await _person(db_session, project, "web:old", created_at=long_ago, last_inbound_at=NOW + DAY)
    await _person(db_session, project, "web:quiet", created_at=long_ago, channel="email")
    db_session.add(LeadTag(project_id=pid, subscriber_id="web:quiet", tag="vip, gold"))
    for i in range(4):
        await _person(db_session, project, f"web:{i}")

    async def ids(**params: Any) -> set[str]:
        return {c["subscriber_id"] for c in (await boss.get("/api/contacts", params=params)).json()}

    assert "web:old" in await ids() and len(await ids()) == 3
    assert await ids(tag="vip, gold") == await ids(channel="email") == {"web:quiet"}
    day = {"from_ms": 1_620_086_400_000, "to_ms": 1_620_172_800_000}  # 4 May 2021
    assert await ids(**day) == {"web:old", "web:quiet"}
    assert await ids(from_ms=day["to_ms"], channel="email") == set()

    seen = (await boss.get("/api/contacts/overview")).json()
    assert seen["channels"] == {"web": 5, "email": 1}
    assert seen["tags"] == [{"tag": "vip, gold", "count": 1}] and seen["first_at"][:4] == "2021"
    assert (await boss.get("/api/contacts/overview", params=day)).json()["channels"] == {
        "web": 1, "email": 1,
    }  # fmt: skip

    async def sheet(**params: Any) -> list[list[str]]:
        r = await boss.get("/api/exports/contacts.csv", params=params)
        assert r.status_code == 200
        return list(csv.reader(io.StringIO(r.text)))[1:]

    assert len(await sheet()) == 6
    assert [row[5] for row in await sheet(channel="email", **day)] == ["vip, gold"]
    for bad in ({"from_ms": -1}, {"to_ms": 10**20}, {"channel": "fax"}):
        assert (await boss.get("/api/contacts", params=bad)).status_code == 422


# --- look-alikes and the report ------------------------------------------------------------------


async def test_a_day_with_hundreds_of_tickets_is_grouped_at_once(
    db_session: AsyncSession, project: Project
) -> None:
    import numpy as np

    from app.services.bot.embedder import to_bytes

    await _person(db_session, project, "web:a")
    rng = np.random.default_rng(1)
    kinds = rng.normal(size=(5, 384)).astype("float32")
    kinds /= np.linalg.norm(kinds, axis=1, keepdims=True)
    for i in range(300):
        db_session.add(
            Ticket(
                project_id=project.id, subscriber_id="web:a", subject=f"S{i}", source="customer",
                channel="web", status="closed", category="refund", due_at_ms=NOW,
                created_at_ms=NOW - 1000, updated_at_ms=NOW, embedding=to_bytes(kinds[[i % 5]]),
            )
        )
    await db_session.commit()
    began = time.perf_counter()
    groups = await ticket_ai.trending(db_session, project, NOW)
    assert time.perf_counter() - began < 1
    assert [g["count"] for g in groups] == [60] * 5


async def test_the_report_counts_only_what_the_person_may_see(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    for sid in ("web:a", "web:b"):
        await _person(db_session, project, sid)
        await _ticket(db_session, project, sid, assignee="tara" if sid == "web:a" else None)
    body = {
        "username": "tara", "display_name": "Tara", "password": "long-enough-test-1",
        "project_ids": [project.id], "project_scopes": {str(project.id): "teams"},
    }  # fmt: skip
    assert (await boss.post("/api/team", json=body)).status_code < 300
    assert (await boss.get("/api/tickets/report")).json()["opened"] == 2
    await boss.post(
        "/api/auth/login", json={"username": "tara", "password": "long-enough-test-1"}
    )
    mine = (await boss.get("/api/tickets/report")).json()
    assert (mine["opened"], mine["open_now"]) == (1, 1)
    assert (await boss.get("/api/contacts/overview")).status_code == 403
