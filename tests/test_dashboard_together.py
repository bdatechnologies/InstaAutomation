"""The Dashboard: right numbers, and a whole team opening it at the same moment."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.models.flow import Flow, FlowSend
from app.models.lead import Lead
from app.models.link import LinkClick, TrackedLink
from app.models.message import Message
from app.models.project import Project
from app.models.ticket import Ticket
from app.services import shared_result as shared
from tests.test_api_routes import _login

SUMMARY = "/api/analytics/summary"


def _message(pid: int, sid: str) -> Message:
    return Message(project_id=pid, subscriber_id=sid, role="lead", text="hi", created_at_ms=1)


async def _summary(client: AsyncClient, pid: int) -> dict[str, float]:
    got = await client.get(SUMMARY, headers={"X-Project-Id": str(pid)})
    assert got.status_code == 200
    return dict(got.json())


async def test_test_chats_and_other_projects_stay_out(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    other = Project(name="Other")
    db_session.add(other)
    await db_session.flush()
    db_session.add_all(
        [
            Lead(project_id=project.id, subscriber_id="web:1", channel="web"),
            Lead(project_id=project.id, subscriber_id="web:t", channel="web", is_test=True),
            # The same person in another project, where they are a test.
            Lead(project_id=other.id, subscriber_id="web:1", channel="web", is_test=True),
        ]
    )
    await db_session.flush()
    db_session.add_all(
        [_message(project.id, "web:1") for _ in range(3)]
        + [_message(project.id, "web:t") for _ in range(5)]
        + [_message(other.id, "web:1") for _ in range(7)]
    )
    await db_session.commit()
    await _login(api_client)

    mine = await _summary(api_client, project.id)
    assert (mine["leads"], mine["messages"]) == (1, 3)
    theirs = await _summary(api_client, other.id)
    assert (theirs["leads"], theirs["messages"]) == (0, 0)


async def test_link_ctr_never_passes_100_and_failed_messages_are_not_sends(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _login(api_client)
    assert (await _summary(api_client, project.id))["ctr_percent"] == 0
    flow = Flow(project_id=project.id, name="F", trigger_type="message_contains", keyword="hi")
    db_session.add(flow)
    await db_session.flush()
    for state in ("sent", "failed", "failed"):
        db_session.add(
            FlowSend(flow_id=flow.id, node_id="m", subscriber_id="a", status=state, created_at_ms=1)
        )
    for who in ("a", "b"):
        db_session.add(
            TrackedLink(
                code=who,
                project_id=project.id,
                subscriber_id=who,
                target_url="https://x.example.com",
                created_at_ms=1,
            )
        )
    db_session.add_all([LinkClick(code="a", subscriber_id="a", created_at_ms=n) for n in range(5)])
    await db_session.commit()
    got = await _summary(api_client, project.id)
    assert got["flow_sends"] == 1
    assert got["ctr_percent"] == 50  # one of the two links was opened, however often


async def test_a_whole_team_opening_it_counts_once(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _login(api_client)
    counted = 0

    async def slow(_db: AsyncSession, _pid: int) -> dict[str, float]:
        nonlocal counted
        counted += 1
        await asyncio.sleep(0.01)
        return {"leads": 1, "messages": 2, "flow_sends": 3, "ctr_percent": 4.0}

    ticks = iter(range(0, 1000, 5))  # every count seems to take 5 seconds
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    with (
        patch("app.api.routes.analytics._count_summary", slow),
        patch.object(shared, "get_redis", lambda: redis),
        patch.object(shared, "time", SimpleNamespace(monotonic=lambda: next(ticks))),
    ):
        seen = await asyncio.gather(*(_summary(api_client, project.id) for _ in range(10)))
    assert counted == 1
    assert all(s["messages"] == 2 for s in seen)


async def test_late_open_tickets_come_with_the_open_count(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    """The Dashboard asks for both in one go."""
    await _login(api_client)
    now = int(time.time() * 1000)
    db_session.add(Lead(project_id=project.id, subscriber_id="web:1", channel="web"))
    await db_session.flush()
    for n, (state, due) in enumerate(
        [("open", now - 1000), ("open", now + 9_000_000), ("pending", now - 1000)], 1
    ):
        db_session.add(
            Ticket(
                project_id=project.id,
                subscriber_id="web:1",
                subject=f"T{n}",
                status=state,
                source="agent",
                channel="web",
                due_at_ms=due,
                created_at_ms=now,
                updated_at_ms=now,
            )
        )
    await db_session.commit()
    head = {"X-Project-Id": str(project.id)}
    got = (await api_client.get("/api/tickets/counts?status=open", headers=head)).json()
    assert (got["all"], got["overdue"]) == (2, 1)
    late = await api_client.get("/api/tickets/counts?status=open&overdue=true", headers=head)
    assert late.json()["all"] == got["overdue"]


async def test_recent_chats_are_in_the_inbox_order(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    """A chat the team just wrote in comes first, though its customer has been quiet for long."""
    await _login(api_client)
    for n in range(60):
        db_session.add(
            Lead(
                project_id=project.id,
                subscriber_id=f"web:{n}",
                channel="web",
                last_inbound_at=1000 + n,
            )
        )
    db_session.add(Lead(project_id=project.id, subscriber_id="web:new", channel="web"))
    await db_session.flush()
    for n in range(60):
        db_session.add(_message(project.id, f"web:{n}"))
        await db_session.flush()
    for sid in ("web:0", "web:new"):  # answered, and started by the team
        db_session.add(
            Message(
                project_id=project.id, subscriber_id=sid, role="agent", text="yo", created_at_ms=2
            )
        )
        await db_session.flush()
    await db_session.commit()
    head = {"X-Project-Id": str(project.id)}
    got = (await api_client.get("/api/inbox/overview", headers=head)).json()
    assert [t["subscriber_id"] for t in got["threads"]] == [
        "web:new", "web:0", "web:59", "web:58", "web:57",
    ]  # fmt: skip


def test_counting_never_uses_the_small_shared_memory() -> None:
    """/dev/shm is 64 MB in a Docker database: helper processes filled it and pages failed."""
    with patch.object(database, "create_async_engine", AsyncMock()) as made:
        database.create_engine_from_url("postgresql+asyncpg://u:p@db/x")
    settings = made.call_args.kwargs["connect_args"]["server_settings"]
    assert settings["max_parallel_workers_per_gather"] == "0"
