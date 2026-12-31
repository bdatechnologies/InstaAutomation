"""The small lines on the Reports cards: solved by the bot and the team's reply time, day by day."""

import time
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services.chat_rounds import DAY_MS, period_start_ms
from tests.test_api_routes import _login

MIN = 60_000


async def _days(client: AsyncClient, pid: int, tz: int = 0, team: str = "") -> list[dict[str, Any]]:
    got = await client.get(
        f"/api/reports?days=7&tz_offset_min={tz}{team}", headers={"X-Project-Id": str(pid)}
    )
    assert got.status_code == 200, got.text
    return list(got.json()["daily_volume"])


def _chat(pid: int, sid: str, *said: tuple[str, int], closed: int | None, **more: Any) -> list[Any]:
    status = "closed" if closed else "open"
    lead = Lead(
        project_id=pid,
        subscriber_id=sid,
        channel="web",
        conversation_status=status,
        closed_at=closed,
        **more,
    )
    return [
        lead,
        *(
            Message(project_id=pid, subscriber_id=sid, role=role, text="x", created_at_ms=at)
            for role, at in said
        ),
    ]


async def test_each_day_has_its_own_chats(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _login(api_client)
    pid = project.id
    today = period_start_ms(int(time.time() * 1000), 1, 0)
    two, three = today - 2 * DAY_MS, today - 3 * DAY_MS
    noon = 720 * MIN
    chats = [
        _chat(pid, "bot", ("lead", two + noon), ("bot", two + noon + 1), closed=two + noon + 9),
        _chat(pid, "team", ("lead", two + noon), ("agent", two + noon + 4 * MIN), closed=two + noon + 5 * MIN),
        # Answered on one day, closed on the next: each counts on its own day.
        _chat(pid, "late", ("lead", three + noon), ("agent", three + noon + 10 * MIN), closed=two + noon),
        _chat(pid, "open", ("lead", three + noon), ("agent", three + noon + 20 * MIN), closed=None),
        _chat(pid, "silent", ("lead", two + noon), closed=two + noon + 5),  # nobody answered
        _chat(pid, "test", ("lead", two + noon), ("bot", two + noon + 1), closed=two + noon + 9, is_test=True),
    ]
    for chat in chats:
        db_session.add(chat[0])
    await db_session.flush()
    db_session.add_all([m for chat in chats for m in chat[1:]])
    await db_session.commit()

    days = await _days(api_client, pid)
    assert len(days) == 7
    then, before = days[-3], days[-4]
    assert (then["bot_solved"], then["closed_answered"]) == (1, 3)
    assert (then["team_replied"], then["team_reply_ms"]) == (1, 4 * MIN)
    assert (before["bot_solved"], before["closed_answered"]) == (0, 0)
    assert (before["team_replied"], before["team_reply_ms"]) == (2, 15 * MIN)
    # Nothing to measure is not the same as answering at once.
    assert (days[-1]["team_replied"], days[-1]["team_reply_ms"]) == (0, None)


async def test_days_are_the_viewers_own_and_add_up(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _login(api_client)
    pid = project.id
    # 21:00 UTC is already the next day in India.
    at = period_start_ms(int(time.time() * 1000), 1, 0) - 2 * DAY_MS - 180 * MIN
    lead, *said = _chat(pid, "a", ("lead", at), ("bot", at + 1), closed=at + 2)
    db_session.add(lead)
    await db_session.flush()
    db_session.add_all(said)
    await db_session.commit()
    dates = {
        tz: [d["date"] for d in await _days(api_client, pid, tz) if d["closed_answered"]]
        for tz in (0, 330)
    }
    assert len(dates[0]) == len(dates[330]) == 1
    assert dates[330][0] > dates[0][0]
    assert not any(d["closed_answered"] for d in await _days(api_client, pid, 0, "&team=7"))
