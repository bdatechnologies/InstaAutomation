"""Bells and phone pop-ups reach only people who can open that project and that chat."""

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inbox_team import InboxTeam
from app.models.lead import Lead
from app.models.notification import Notification
from app.models.project import Project
from app.models.push import PushSubscription
from app.models.ticket import Ticket
from app.services.bot.ticket_flow import reopen_by_customer
from app.services.notifications import add_notifications, project_usernames
from app.services.push import project_recipients
from app.services.tickets import create_ticket, display_id, now_ms, on_customer_message, set_status
from tests.test_chat_access import PW, _admin, _login, _setup

ALL = ["admin", "boss", "maya", "nina", "off", "ravi", "tara"]


async def _people(client: AsyncClient, db: AsyncSession) -> tuple[Project, Project, dict[str, int]]:
    """tara: teams only, ravi: agent, maya: manager, boss: extra admin, off: account turned off,
    nina: only on the other project."""
    project, ids = await _setup(client, db)
    other = Project(name="Other")
    db.add(other)
    await db.commit()
    db.add(Lead(project_id=other.id, subscriber_id="web:other", channel="web", first_name="Olga"))
    await db.commit()
    for name, extra in (
        ("maya", {"project_ids": [project.id], "project_scopes": {str(project.id): "manager"}}),
        ("boss", {"is_admin": True}),
        ("off", {"project_ids": [project.id]}),
        ("nina", {"project_ids": [other.id]}),
    ):
        made = await client.post(
            "/api/team", json={"username": name, "display_name": name, "password": PW, **extra}
        )
        assert made.status_code == 201
        ids[name] = made.json()["id"]
    await client.patch(f"/api/team/{ids['off']}", json={"is_active": False})
    for name in ALL:
        db.add(PushSubscription(
            username=name, endpoint=f"https://fcm.googleapis.com/{name}", p256dh="k" * 12,
            auth="a" * 8, role="agent",
        ))
    await db.commit()
    return project, other, ids


async def _ring(db: AsyncSession, project: Project, sid: str, kind: str = "message") -> None:
    await add_notifications(db, project.id, ALL, kind, sid, "New message", sid)
    await db.commit()


async def _bell(client: AsyncClient) -> tuple[set[str], int, int]:
    data = (await client.get("/api/notifications")).json()
    return {i["subscriber_id"] for i in data["items"]}, data["unread"], data["unread_messages"]


async def test_each_project_reaches_only_its_own_people(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, other, _ = await _people(api_client, db_session)
    here = ["admin", "boss", "maya", "ravi", "tara"]
    there = ["admin", "boss", "nina"]
    for p, expected in ((project, here), (other, there)):
        assert sorted(await project_usernames(db_session, p.id)) == expected
        subs = await project_recipients(db_session, p.id)
        assert sorted(s.username for s in subs) == expected  # phones too, extra admins included

    await _ring(db_session, project, "web:none")
    await _ring(db_session, other, "web:other")
    for name, seen in (
        ("tara", set()), ("ravi", {"web:none"}), ("maya", {"web:none"}),
        ("nina", {"web:other"}), ("boss", {"web:none", "web:other"}),
    ):
        await _login(api_client, name)
        assert await _bell(api_client) == (seen, len(seen), len(seen)), name


async def test_leaving_or_being_limited_hides_old_entries(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, other, ids = await _people(api_client, db_session)
    for sid in ("web:none", "web:billing"):
        await _ring(db_session, project, sid)
    await _login(api_client, "ravi")
    assert (await _bell(api_client))[1] == 2

    # Limited to their teams' chats: previews of other chats go, their own team's stay.
    await _admin(api_client)
    await api_client.patch(f"/api/team/{ids['ravi']}", json={
        "project_ids": [project.id], "project_scopes": {str(project.id): "teams"},
    })
    await _login(api_client, "ravi")
    assert await _bell(api_client) == ({"web:billing"}, 1, 1)

    # Moved to another project: nothing of the first one is left.
    await _admin(api_client)
    await api_client.patch(f"/api/team/{ids['ravi']}", json={"project_ids": [other.id]})
    await _login(api_client, "ravi")
    assert await _bell(api_client) == (set(), 0, 0)


async def test_ticket_given_to_a_team_only_teammate_rings(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _setup(api_client, db_session)
    made = await api_client.post(
        "/api/tickets", json={"subscriber_id": "web:none", "subject": "Broken"}
    )
    await api_client.patch(f"/api/tickets/{made.json()['id']}", json={"assignee": "tara"})
    await _login(api_client, "tara")
    items = (await api_client.get("/api/notifications")).json()["items"]
    assert [(i["kind"], i["body"]) for i in items] == [("ticket", "Broken")]


async def test_bell_can_show_one_project(api_client: AsyncClient, db_session: AsyncSession) -> None:
    project, other, _ = await _people(api_client, db_session)
    await _ring(db_session, project, "web:none")
    await _ring(db_session, project, "web:mine")
    await _ring(db_session, other, "web:other")
    await _login(api_client, "boss")

    async def bell(query: str = "") -> tuple[int, int, int]:
        data = (await api_client.get(f"/api/notifications{query}")).json()
        return len(data["items"]), data["unread"], data["unread_messages"]

    # Every project in the bell, but the dot on Inbox only counts the selected one.
    assert await bell(f"?current={other.id}") == (3, 3, 1)
    assert await bell(f"?project_id={project.id}&current={project.id}") == (2, 2, 2)

    # Mark read and Clear only touch what the bell shows.
    await api_client.post(f"/api/notifications/read-all?project_id={project.id}")
    assert await bell() == (3, 1, 1)
    await api_client.delete(f"/api/notifications?project_id={project.id}")
    assert await bell() == (1, 1, 1)

    # Asking for a project that isn't yours shows nothing.
    await _login(api_client, "nina")
    assert await bell(f"?project_id={project.id}&current={project.id}") == (0, 0, 0)


async def _bells(db: AsyncSession, sid: str) -> dict[str, str]:
    """Who has a ticket alert for this chat, and what it says."""
    rows = await db.scalars(
        select(Notification).where(Notification.kind == "ticket", Notification.subscriber_id == sid)
    )
    return {n.username: n.title for n in rows}


async def _new_ticket(db: AsyncSession, project: Project, actor: str = "customer") -> str:
    lead = Lead(project_id=project.id, subscriber_id="web:new", channel="web", first_name="Asha")
    db.add(lead)
    await db.commit()
    return await _ticket_for(db, project, lead, actor)


async def _ticket_for(db: AsyncSession, project: Project, lead: Lead, actor: str) -> str:
    ticket = await create_ticket(
        db, project, lead, subject="Can't log in", source="customer", actor=actor, at_ms=now_ms()
    )
    return f"New ticket #{display_id(ticket)}"


async def test_new_ticket_without_team_or_person_rings_for_admins_and_managers(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _, _ = await _people(api_client, db_session)
    title = await _new_ticket(db_session, project)
    assert await _bells(db_session, "web:new") == {"admin": title, "boss": title, "maya": title}


async def test_new_ticket_made_by_an_admin_does_not_ring_for_them(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _, _ = await _people(api_client, db_session)
    title = await _new_ticket(db_session, project, "agent:boss")
    assert await _bells(db_session, "web:new") == {"admin": title, "maya": title}


async def test_new_ticket_in_a_persons_chat_rings_for_that_person(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _, _ = await _people(api_client, db_session)
    lead = Lead(
        project_id=project.id, subscriber_id="web:new", channel="web",
        metadata_json={"assigned_to": "ravi"},
    )
    db_session.add(lead)
    await db_session.commit()
    title = await _ticket_for(db_session, project, lead, "customer")
    assert await _bells(db_session, "web:new") == {"ravi": title + " in your chat"}


async def test_new_ticket_rings_for_admins_when_nobody_else_can_get_it(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """The person was switched off, or the team has nobody in it: it must not go unseen."""
    project, _, _ = await _people(api_client, db_session)
    empty = InboxTeam(project_id=project.id, name="Empty", members=[], created_at_ms=1)
    db_session.add(empty)
    await db_session.commit()
    for sid, meta in (("web:off", {"assigned_to": "off"}), ("web:empty", {"team_id": empty.id})):
        lead = Lead(project_id=project.id, subscriber_id=sid, channel="web", metadata_json=meta)
        db_session.add(lead)
        await db_session.commit()
        await _ticket_for(db_session, project, lead, "customer")
        assert set(await _bells(db_session, sid)) == {"admin", "boss", "maya"}, sid


async def test_new_ticket_rings_once_for_the_team_and_the_chats_person(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _, _ = await _people(api_client, db_session)
    team = InboxTeam(project_id=project.id, name="Care", members=["tara", "ravi"], created_at_ms=1)
    db_session.add(team)
    await db_session.commit()
    for sid, person, expected in (
        ("web:in", "ravi", {"tara", "ravi"}), ("web:out", "maya", {"tara", "ravi", "maya"}),
    ):
        lead = Lead(project_id=project.id, subscriber_id=sid, channel="web",
                    metadata_json={"team_id": team.id, "assigned_to": person})
        db_session.add(lead)
        await db_session.commit()
        await _ticket_for(db_session, project, lead, "customer")
        names = (await db_session.scalars(
            select(Notification.username).where(Notification.subscriber_id == sid)
        )).all()
        assert sorted(names) == sorted(expected), sid


@pytest.mark.parametrize("how", ["button", "message"])
async def test_a_ticket_the_customer_reopens_rings_for_the_same_people(
    api_client: AsyncClient, db_session: AsyncSession, how: str
) -> None:
    project, _, _ = await _people(api_client, db_session)
    team = InboxTeam(project_id=project.id, name="Care", members=["tara"], created_at_ms=1)
    db_session.add(team)
    await db_session.commit()
    for sid, meta, expected in (
        ("web:free", {}, {"admin": "", "boss": "", "maya": ""}),
        ("web:ravis", {"assigned_to": "ravi"}, {"ravi": " in your chat"}),
        ("web:care", {"team_id": team.id}, {"tara": " for Care"}),
    ):
        lead = Lead(project_id=project.id, subscriber_id=sid, channel="web", metadata_json=meta)
        db_session.add(lead)
        await db_session.commit()
        await _ticket_for(db_session, project, lead, "customer")
        ticket = (
            await db_session.scalars(select(Ticket).where(Ticket.subscriber_id == sid))
        ).one()
        await set_status(db_session, ticket, "resolved", "agent:boss", now_ms())
        await db_session.execute(delete(Notification))
        await db_session.commit()
        if how == "button":
            await reopen_by_customer(db_session, project, lead, display_id(ticket), now_ms())
        else:
            await on_customer_message(db_session, project.id, sid, now_ms())
            await db_session.commit()
        assert ticket.status == "open"
        title = f"Ticket #{display_id(ticket)} reopened"
        assert await _bells(db_session, sid) == {w: title + t for w, t in expected.items()}
        # Writing again, or tapping twice, changes nothing more.
        await on_customer_message(db_session, project.id, sid, now_ms())
        await db_session.commit()
        rows = await db_session.scalars(
            select(Notification).where(
                Notification.kind == "ticket", Notification.subscriber_id == sid
            )
        )
        assert len(rows.all()) == len(expected)
