"""The small lines on the Dashboard's cards: what came in on each of the last days."""

import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.flow import Flow, FlowSend
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services.chat_rounds import period_start_ms
from tests.test_api_routes import _login

DAY = 86_400_000


async def _trend(client: AsyncClient, pid: int, tz: int = 0) -> dict[str, list[Any]]:
    got = await client.get(
        f"/api/analytics/trend?tz_offset_min={tz}", headers={"X-Project-Id": str(pid)}
    )
    assert got.status_code == 200, got.text
    return dict(got.json())


def _midnight(days_ago: int, tz: int = 0) -> int:
    return period_start_ms(int(time.time() * 1000), days_ago + 1, tz)


def _said(pid: int, sid: str, at_ms: int) -> Message:
    return Message(project_id=pid, subscriber_id=sid, role="lead", text="hi", created_at_ms=at_ms)


def _came(pid: int, sid: str, at_ms: int, test: bool = False) -> Lead:
    at = datetime.fromtimestamp(at_ms / 1000, UTC)
    return Lead(project_id=pid, subscriber_id=sid, channel="web", created_at=at, is_test=test)


async def test_nothing_yet_is_a_flat_line(api_client: AsyncClient, project: Project) -> None:
    await _login(api_client)
    got = await _trend(api_client, project.id)
    assert got["leads"] == got["messages"] == got["flow_sends"] == [0] * 15
    first, last = date.fromisoformat(got["days"][0]), date.fromisoformat(got["days"][-1])
    assert last == datetime.now(UTC).date() and last - first == timedelta(days=14)


async def test_each_day_counts_its_own_without_tests_failures_or_other_projects(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    pid = project.id
    other = Project(name="Other")
    flow = Flow(project_id=pid, name="F", trigger_type="message_contains", keyword="hi")
    db_session.add_all([other, flow])
    await db_session.flush()
    yesterday, oldest = _midnight(1), _midnight(14)
    db_session.add_all(
        [
            _came(pid, "a", yesterday),  # the first moment of a day
            _came(pid, "b", yesterday + DAY - 1),  # and the last
            _came(pid, "old", oldest - 1),  # just before the line begins
            _came(pid, "edge", oldest),
            _came(pid, "t", yesterday, test=True),
            _came(other.id, "a", yesterday),
        ]
    )
    await db_session.flush()
    db_session.add_all(
        [_said(pid, "a", yesterday), _said(pid, "a", yesterday + DAY - 1)]
        + [_said(pid, "a", oldest), _said(pid, "a", oldest - 1)]
        + [_said(pid, "t", yesterday), _said(other.id, "a", yesterday)]
    )
    db_session.add_all(
        FlowSend(flow_id=flow.id, node_id="m", subscriber_id="a", status=s, created_at_ms=yesterday)
        for s in ("sent", "failed")
    )
    await db_session.commit()
    await _login(api_client)

    got = await _trend(api_client, pid)
    assert got["leads"] == [1] + [0] * 12 + [2, 0]
    assert got["messages"] == [1] + [0] * 12 + [2, 0]
    assert got["flow_sends"] == [0] * 13 + [1, 0]


async def test_a_day_is_the_viewers_own(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    """Just after midnight in India it is still the day before in London."""
    tz = 330
    at = _midnight(3, tz) + 60_000
    db_session.add(_came(project.id, "a", at))
    await db_session.flush()
    db_session.add(_said(project.id, "a", at))
    await db_session.commit()
    await _login(api_client)

    india = await _trend(api_client, project.id, tz)
    assert (india["leads"][11], india["messages"][11]) == (1, 1)
    london = await _trend(api_client, project.id)
    day = datetime.fromtimestamp(at / 1000, UTC).date().isoformat()
    assert london["leads"][london["days"].index(day)] == 1
    assert day < india["days"][11]


async def test_only_for_people_signed_in(api_client: AsyncClient, project: Project) -> None:
    got = await api_client.get(
        "/api/analytics/trend", headers={"X-Project-Id": str(project.id)}
    )
    assert got.status_code == 401
