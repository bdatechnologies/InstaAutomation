"""Two messages handled at the same moment: neither may be lost, and none saved twice.

The tests share one database session, so the "other" message is saved at the exact point where
the two used to collide.
"""

import time
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.flow import Flow, FlowStart
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import conversations, whatsapp
from app.services.comments import handle_comment
from app.services.flow.engine import begin_flow
from app.services.meta.parser import ParsedComment
from app.workers import tasks
from tests.test_webhook_routing import GRAPH, dm, sent  # noqa: F401 - a fixture


async def _texts(db: AsyncSession, sid: str) -> list[str]:
    rows = await db.scalars(select(Message.text).where(Message.subscriber_id == sid).order_by(Message.id))
    return list(rows)


async def _other_saves(db: AsyncSession, pid: int, sid: str, text: str, mid: str, **lead: Any) -> None:
    await db.execute(insert(Lead).values(project_id=pid, subscriber_id=sid, **lead))
    await db.execute(
        insert(Message).values(
            project_id=pid, subscriber_id=sid, role="lead", text=text, mid=mid,
            attachments=[], created_at_ms=int(time.time() * 1000),
        )
    )


@pytest.fixture
async def project(db_session: AsyncSession) -> Project:
    row = Project(name="A", ig_token="tok", ig_user_id="acct")
    db_session.add(row)
    await db_session.commit()
    return row


async def test_new_instagram_customer_writes_twice_at_once(
    db_session: AsyncSession, fake_redis: Any, sent: Any, project: Project,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_profile(token: str, user_id: str) -> None:
        if not await _texts(db_session, "fan"):
            await _other_saves(db_session, project.id, "fan", "Hi", "m1")

    monkeypatch.setattr(tasks, "fetch_profile", slow_profile)
    entry = dm("acct", "fan", "What is the price?", "m2")
    await tasks.process_webhook_payload({}, {"object": "instagram", "entry": [entry]}, 1)
    assert await _texts(db_session, "fan") == ["Hi", "What is the price?"]


async def test_instagram_repeat_does_not_lose_the_next_message(
    db_session: AsyncSession, fake_redis: Any, sent: Any, project: Project,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_profile(token: str, user_id: str) -> None:
        if not await _texts(db_session, "fan"):
            await _other_saves(db_session, project.id, "fan", "Hi", "m1")

    monkeypatch.setattr(tasks, "fetch_profile", slow_profile)
    entry = dm("acct", "fan", "Hi", "m1")  # the very message that was just saved
    entry["messaging"] += dm("acct", "fan", "New one", "m2")["messaging"]
    await tasks.process_webhook_payload({}, {"object": "instagram", "entry": [entry]}, 1)
    assert await _texts(db_session, "fan") == ["Hi", "New one"]


@pytest.mark.parametrize(("mid", "expected"), [("w2", ["Hi", "Price?"]), ("w1", ["Hi"])])
async def test_new_whatsapp_customer_writes_twice_at_once(
    db_session: AsyncSession, fake_redis: Any, project: Project,
    monkeypatch: pytest.MonkeyPatch, mid: str, expected: list[str],
) -> None:
    sid = whatsapp.subscriber_id_for("919800000001", "919800000001@c.us")
    real = conversations.add_contact

    async def after_the_other(db: AsyncSession, lead: Lead) -> tuple[Lead, bool]:
        await _other_saves(db, project.id, sid, "Hi", "w1", channel="whatsapp")
        return await real(db, lead)

    monkeypatch.setattr(whatsapp, "add_contact", after_the_other)
    event = {"id": mid, "chat": "919800000001@c.us", "number": "919800000001", "text": "Price?"}
    await whatsapp.import_message(db_session, project, event)
    assert await _texts(db_session, sid) == expected


async def _price_flow(db: AsyncSession, project: Project, repeat: bool) -> Flow:
    graph = {**GRAPH, "nodes": [{"id": "t", "type": "trigger", "data": {"repeat": repeat}}, GRAPH["nodes"][1]]}
    flow = Flow(
        project_id=project.id, name="Prices", trigger_type="comment", keyword="price",
        status="published", enabled=True, draft_graph=graph, published_graph=graph,
    )
    db.add(flow)
    await db.commit()
    return flow


async def test_same_comment_twice_at_once_sends_one_dm(
    db_session: AsyncSession, fake_redis: Any, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = await _price_flow(db_session, project, repeat=True)
    comment = ParsedComment(
        comment_id="c1", subscriber_id="fan", username="fan", media_id="p", text="price", created_at_ms=1
    )
    dms: list[str] = []
    second: list[str | None] = []

    async def handle() -> str | None:
        return await handle_comment(
            db_session, comment, project=project, flows=[flow], hourly_dm_limit=250, now_ms=1
        )

    async def send_dm(*_: Any, **__: Any) -> str:
        dms.append("price list")
        if len(dms) == 1:
            second.append(await handle())  # the repeat arrives while the first DM is going out
        return f"out-{len(dms)}"

    monkeypatch.setattr("app.services.flow.engine.send_private_reply", send_dm)
    assert await handle() == "sent"
    assert (len(dms), second) == (1, [None])
    assert await handle() is None  # and a later repeat is known
    assert not await fake_redis.keys("*comment-busy*")


async def test_automation_started_by_another_message_at_that_moment(
    db_session: AsyncSession, fake_redis: Any, sent: Any, project: Project,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = await _price_flow(db_session, project, repeat=False)
    lead = Lead(project_id=project.id, subscriber_id="fan")
    db_session.add(lead)
    await db_session.commit()
    real = db_session.scalar

    async def scalar(stmt: Any, *args: Any, **kw: Any) -> Any:
        found = await real(stmt, *args, **kw)
        if "flow_starts" in str(stmt) and found is None:
            await db_session.execute(
                insert(FlowStart).values(
                    flow_id=flow.id, subscriber_id="fan", status="sending", created_at_ms=1
                )
            )
        return found

    monkeypatch.setattr(db_session, "scalar", scalar)
    assert await begin_flow(db_session, flow, lead, "tok", "acct") is None
    assert sent == []
