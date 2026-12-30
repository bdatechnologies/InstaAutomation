"""Team and Reports: several admins at once, people who left, and exports with years of chats."""

import csv
import io
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import analytics
from app.models.inbox_team import InboxTeam
from app.models.lead import Lead, LeadTag
from app.models.message import Message
from app.models.project import Project
from app.models.ticket import Ticket
from app.services import shared_result as shared
from app.services.chat_rounds import DAY_MS
from tests.test_flow_history import _login

NOW = int(time.time() * 1000)
MIN = 60_000


@pytest.fixture
async def boss(api_client: AsyncClient, project: Project) -> AsyncClient:
    await _login(api_client, project)
    return api_client


async def _add(boss: AsyncClient, project: Project, name: str, **kw: Any) -> Any:
    body = {
        "username": name, "display_name": name.title(), "password": "long-enough-test-1",
        "project_ids": [project.id], **kw,
    }  # fmt: skip
    return await boss.post("/api/team", json=body)


async def _chat(
    db: AsyncSession, project: Project, sid: str, says: list[tuple[str, int]], **kw: Any
) -> None:
    db.add(Lead(project_id=project.id, subscriber_id=sid, **{"channel": "web", **kw}))
    await db.flush()
    for role, at in says:
        by = "tara" if role == "agent" else None
        db.add(
            Message(
                project_id=project.id, subscriber_id=sid, role=role, text="x",
                created_at_ms=at, author=by,
            )
        )
    await db.commit()


# --- the team -------------------------------------------------------------------------------------


async def test_one_person_per_username_and_email(boss: AsyncClient, project: Project) -> None:
    assert (await _add(boss, project, "Priya", email="p@example.com")).status_code == 201
    for name, email in (("priya", ""), ("PRIYA", ""), ("other", "P@example.com")):
        again = await _add(boss, project, name, email=email)
        assert again.status_code == 409 and "already" in again.json()["detail"]


async def test_every_change_to_an_account_waits_its_turn(
    boss: AsyncClient, project: Project
) -> None:
    person = (await _add(boss, project, "tara")).json()["id"]
    with patch("app.api.routes.team.lock_accounts", AsyncMock()) as lock:
        await _add(boss, project, "ravi")
        await boss.patch(f"/api/team/{person}", json={"project_ids": [project.id]})
        await boss.post(f"/api/team/{person}/reset-two-factor")
        await boss.delete(f"/api/team/{person}")
    assert lock.await_count == 4
    assert (await boss.patch(f"/api/team/{person}", json={"is_active": True})).status_code == 404


async def test_someone_who_left_is_in_no_team(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    tara = (await _add(boss, project, "tara")).json()["id"]
    await _add(boss, project, "ravi")
    body = {"name": "Billing", "members": ["tara", "ravi"]}
    team = (await boss.post("/api/inbox/teams", json=body)).json()["id"]
    assert (await boss.delete(f"/api/team/{tara}")).status_code == 204
    # Someone new with the same username doesn't start in it, and the team can still be saved.
    await _add(boss, project, "tara")
    db_session.expire_all()
    kept = await db_session.get(InboxTeam, team)
    assert kept is not None and kept.members == ["ravi"]
    saved = await boss.patch(f"/api/inbox/teams/{team}", json={"members": kept.members})
    assert saved.status_code == 200


# --- the report ----------------------------------------------------------------------------------


async def test_only_this_period_counts_but_everything_open_does(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    old = NOW - 400 * DAY_MS
    rated = {"conversation_rating": {"rating": 5, "rated_at_ms": NOW - MIN, "comment": "late"}}
    await _chat(db_session, project, "web:new", [("lead", NOW - 9 * MIN), ("bot", NOW - 8 * MIN)])
    await _chat(db_session, project, "web:old", [("lead", old)])
    await _chat(db_session, project, "web:blocked", [("lead", old)], status="blocked")
    await _chat(
        db_session, project, "web:rated", [("lead", old)],
        conversation_status="closed", closed_at=old, metadata_json=rated,
    )
    await _chat(
        db_session, project, "web:closed", [("lead", old), ("bot", old + MIN)],
        conversation_status="closed", closed_at=NOW - MIN,
    )
    for rating, at in ((1, NOW - MIN), (3, old)):
        db_session.add(
            Ticket(
                project_id=project.id, subscriber_id="web:old", subject="S", status="resolved",
                source="customer", channel="web", due_at_ms=NOW, created_at_ms=old,
                updated_at_ms=at, resolved_at_ms=at, rating=rating,
            )
        )
    await db_session.commit()
    seen = (await boss.get("/api/reports?days=7")).json()
    assert seen["summary"]["conversations"] == 1
    assert seen["summary"]["open_conversations"] == 2  # the new one and the old one
    assert (seen["summary"]["closed_conversations"], seen["summary"]["bot_solved"]) == (1, 1)
    assert (seen["csat"]["count"], seen["csat"]["average"]) == (2, 3.0)
    assert seen["teams"][-1]["open"] == 2


async def test_a_slow_report_is_counted_once_for_everyone(
    boss: AsyncClient, project: Project
) -> None:
    clock = iter(range(0, 1000, 5))  # every look at the clock: 5 seconds later
    with (
        patch.object(analytics, "_count_report", AsyncMock(return_value={"days": 7})) as count,
        patch.object(shared, "time", SimpleNamespace(monotonic=lambda: next(clock))),
    ):
        for _ in range(3):
            assert (await boss.get("/api/reports?days=7")).json() == {"days": 7}
        assert count.await_count == 1
        await boss.get("/api/reports?days=7&team=none")
        await boss.get("/api/reports?days=30")
        assert count.await_count == 3


async def test_a_quick_report_is_always_fresh(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    for n in (1, 2):
        await _chat(db_session, project, f"web:{n}", [("lead", NOW - MIN)])
        seen = (await boss.get("/api/reports?days=7")).json()
        assert seen["summary"]["conversations"] == n


# --- the export ----------------------------------------------------------------------------------


async def test_chats_export_says_what_happened(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    pid = project.id
    team = (await boss.post("/api/inbox/teams", json={"name": "Billing"})).json()["id"]
    base = NOW - 60 * MIN
    meta = {"team_id": team, "assigned_to": "tara",
            "conversation_rating": {"rating": 4, "comment": "=1+1"}}
    await _chat(
        db_session, project, "web:a",
        [("agent", base), ("lead", base + MIN), ("bot", base + 2 * MIN), ("agent", base + 4 * MIN)],
        first_name="Asha", metadata_json=meta,
    )
    db_session.add_all(LeadTag(project_id=pid, subscriber_id="web:a", tag=t) for t in ("z", "a, b"))
    await _chat(db_session, project, "web:b", [("agent", base)], first_name="Only us")
    await _chat(db_session, project, "web:c", [("lead", NOW - 90 * DAY_MS)], first_name="Long ago")
    await _chat(db_session, project, "web:t", [("lead", base)], first_name="Test", is_test=True)

    async def rows(query: str) -> list[list[str]]:
        r = await boss.get(f"/api/exports/chats.csv?{query}")
        assert r.status_code == 200
        return list(csv.reader(io.StringIO(r.text)))[1:]

    asha, only_us = await rows("days=7")
    assert (asha[0], asha[5], asha[6]) == ("Asha", "tara", "a, b, z")
    assert asha[9:14] == ["3.0", "4", "1", "4", "'=1+1"]
    assert (only_us[0], only_us[9], only_us[10], only_us[11]) == ("Only us", "", "1", "0")
    assert [r[0] for r in await rows("days=365")] == ["Asha", "Only us", "Long ago"]
    assert [r[0] for r in await rows(f"days=7&team={team}")] == ["Asha"]
    assert [r[0] for r in await rows("days=7&team=none")] == ["Only us"]
    assert await rows("days=7&team=999") == []
