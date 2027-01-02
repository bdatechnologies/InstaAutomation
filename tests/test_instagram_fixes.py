"""Instagram: one person's trouble never stops another's message, and nobody is left waiting."""

import asyncio
import time
import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.models.comment import CommentEvent
from app.models.flow import Flow, FlowRun, FlowStart
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services.bot.engine import BotReply
from app.services.meta.client import MetaAPIError
from app.workers import tasks

BUTTON = {
    "nodes": [
        {"id": "t", "type": "trigger", "data": {}},
        {"id": "m", "type": "message",
         "data": {"text": "Want it?", "buttons": [{"id": "y", "title": "Yes"}]}},
        {"id": "n", "type": "message", "data": {"text": "THE LINK"}},
    ],
    "edges": [
        {"source": "t", "target": "m"}, {"source": "m", "sourceHandle": "y", "target": "n"},
    ],
}


def _now() -> int:
    return int(time.time() * 1000)


def _dm(who: str, mid: str = "", text: str = "", *, echo: bool = False, **more: Any) -> dict:
    a, b = ("me", who) if echo else (who, "me")
    event: dict[str, Any] = {"sender": {"id": a}, "recipient": {"id": b}, "timestamp": _now()}
    if "postback" in more:
        event["postback"] = {"payload": more["postback"], "title": "x"}
    else:
        event["message"] = {"mid": mid, "text": text, **more, **({"is_echo": True} if echo else {})}
    return event


def _hook(*events: dict[str, Any]) -> dict[str, Any]:
    entry = [{"id": "me", "messaging": [e]} for e in events]
    return {"object": "instagram", "entry": entry}


def _comment(cid: str, who: str = "u1") -> dict[str, Any]:
    value = {"id": cid, "from": {"id": who, "username": who}, "text": "link", "media": {"id": "p"}}
    changes = [{"field": "comments", "value": value}]
    return {"object": "instagram", "entry": [{"id": "me", "changes": changes}]}


async def _flow(db: AsyncSession, p: Project, graph: dict[str, Any] = BUTTON, **more: Any) -> Flow:
    flow = Flow(
        project_id=p.id, name="c", trigger_type="comment", keyword="link", status="published",
        enabled=True, draft_graph=graph, published_graph=graph, **more,
    )
    db.add(flow)
    await db.commit()
    return flow


@pytest.fixture
def sent(
    db_session: AsyncSession, fake_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, str]]:
    monkeypatch.setattr(
        tasks, "AsyncSessionLocal",
        async_sessionmaker(bind=db_session.bind, class_=AsyncSession, expire_on_commit=False),
    )
    monkeypatch.setattr(tasks, "_refresh_instagram_photo", AsyncMock())
    out: list[tuple[str, str]] = []

    async def dm(_t: str, _ig: str, to: str, text: str, **_k: Any) -> str:
        out.append((to, text))
        return uuid.uuid4().hex

    for name in ("flow.engine.send_dm", "flow.engine.send_private_reply", "bot.respond.send_dm"):
        monkeypatch.setattr(f"app.services.{name}", dm)
    return out


@pytest.fixture
def no_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "fetch_profile", AsyncMock(return_value=None))


def _bot() -> Any:
    reply = BotReply("answer", "BOT", 0.9, "qa")
    return patch("app.services.bot.respond.answer", AsyncMock(return_value=reply))


async def test_without_a_worker_instagram_is_asked_to_send_it_again(
    api_client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.routes import meta

    monkeypatch.setattr(get_settings(), "META_APP_SECRET", "s")
    monkeypatch.setattr(meta, "verify_meta_signature", lambda *_a: True)
    api_client._transport.app.state.arq = None
    answer = await api_client.post("/meta", json=_hook(_dm("u1", "a", "hi")))
    assert answer.status_code == 503


async def test_instagram_being_slow_loses_no_message(
    db_session: AsyncSession, project: Project, sent: Any
) -> None:
    slow = AsyncMock(side_effect=httpx.ConnectTimeout("slow"))
    with patch.object(httpx.AsyncClient, "request", slow), _bot():
        await tasks.process_webhook_payload({}, _hook(_dm("u1", "a", "1"), _dm("u2", "b", "2")), 1)
    texts = (await db_session.scalars(select(Message.text).where(Message.role == "lead"))).all()
    assert list(texts) == ["1", "2"]


async def test_a_teammate_answering_in_the_app_stops_the_bot(
    db_session: AsyncSession, project: Project, sent: Any, no_profile: None
) -> None:
    with _bot():
        await tasks.process_webhook_payload({}, _hook(_dm("u1", "a", "hi")), _now())
        sent.clear()
        await tasks.process_webhook_payload({}, _hook(_dm("u1", "s", "Sara here", echo=True)), _now())
        await tasks.process_webhook_payload({}, _hook(_dm("u1", "b", "thanks Sara")), _now())
    assert sent == []
    assert await db_session.scalar(select(Message.role).where(Message.mid == "s")) == "agent"


async def test_our_own_message_reported_back_early_does_not_stop_the_bot(
    db_session: AsyncSession, project: Project, sent: Any, no_profile: None
) -> None:
    from app.services.meta.client import note_dm

    with _bot():
        await tasks.process_webhook_payload({}, _hook(_dm("u1", "a", "hi")), _now())
        await note_dm("me", "u1", "On its way")
        await tasks.process_webhook_payload({}, _hook(_dm("u1", "e", "On its way", echo=True)), _now())
    assert await db_session.scalar(select(Lead.bot_paused_at)) is None


async def test_only_a_photo_needs_a_person(
    db_session: AsyncSession, project: Project, sent: Any, no_profile: None
) -> None:
    photo = [{"type": "image", "payload": {"url": "https://x/y.jpg"}}]
    await tasks.process_webhook_payload({}, _hook(_dm("u1", "a", attachments=photo)), _now())
    assert await db_session.scalar(select(Lead.needs_human))


async def test_a_button_tap_opens_the_24_hours_again(
    db_session: AsyncSession, project: Project, sent: Any
) -> None:
    flow = await _flow(db_session, project)
    db_session.add(
        Lead(project_id=project.id, subscriber_id="u1", channel="instagram",
             last_inbound_at=_now() - 3 * 86_400_000)
    )
    await db_session.commit()
    await tasks.process_webhook_payload({}, _comment("c1"), _now())
    tap = _dm("u1", postback=f"FLOW:{flow.id}:m:y")
    await tasks.process_webhook_payload({}, _hook(tap), _now())
    assert [text for _, text in sent] == ["Want it?", "THE LINK"]


@pytest.mark.parametrize("status", [429, 500])
async def test_a_dm_that_failed_does_not_count_as_received(
    db_session: AsyncSession, project: Project, sent: Any, status: int
) -> None:
    await _flow(db_session, project)
    refuse = AsyncMock(side_effect=MetaAPIError(status, "no", 613 if status == 429 else 1))
    with patch("app.services.flow.engine.send_private_reply", refuse):
        await tasks.process_webhook_payload({}, _comment("c1"), _now())
    if status == 429:
        await tasks.drain_queued_comments({})
    else:
        await tasks.process_webhook_payload({}, _comment("c2"), _now())
    assert [text for _, text in sent] == ["Want it?"]


async def test_a_public_reply_that_failed_does_not_send_the_dm_again(
    db_session: AsyncSession, project: Project, sent: Any
) -> None:
    await _flow(db_session, project, public_replies=["Sent you a DM!"])
    refuse = AsyncMock(side_effect=MetaAPIError(429, "no", 613))
    with patch("app.services.comments.send_public_reply", refuse):
        await tasks.process_webhook_payload({}, _comment("c1"), _now())
    assert await db_session.scalar(select(CommentEvent.status)) == "sent"
    await tasks.drain_queued_comments({})
    assert len(sent) == 1


async def _waiting(db: AsyncSession, p: Project, who: dict[str, dict[str, Any]]) -> None:
    graph = {"nodes": [{"id": "n", "type": "message", "data": {"text": "FOLLOWUP"}}], "edges": []}
    flow = await _flow(db, p, graph)
    for name, more in who.items():
        db.add(Lead(project_id=p.id, subscriber_id=name, channel="instagram",
                    last_inbound_at=_now(), **more))
        db.add(FlowRun(flow_id=flow.id, subscriber_id=name, next_node_id="n", after_msg_id=0,
                       run_at_ms=_now() - 1, status="scheduled", created_at_ms=_now() - 60_000))
    await db.commit()


async def test_a_waiting_step_respects_block_and_teammate(
    db_session: AsyncSession, project: Project, sent: Any
) -> None:
    await _waiting(db_session, project, {
        "blocked": {"status": "blocked"},
        "teammate": {"bot_paused_at": _now()},
        "open": {},
    })
    await tasks.run_due_flows({})
    assert sent == [("open", "FOLLOWUP")]


async def test_a_held_comment_of_someone_blocked_meanwhile_is_dropped(
    db_session: AsyncSession, project: Project, sent: Any
) -> None:
    await _flow(db_session, project)
    held = AsyncMock(side_effect=MetaAPIError(429, "no", 613))
    with patch("app.services.flow.engine.send_private_reply", held):
        await tasks.process_webhook_payload({}, _comment("c1"), _now())
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    lead.status = "blocked"
    await db_session.commit()
    await tasks.drain_queued_comments({})
    assert sent == []


async def test_a_restart_before_the_answer_asks_for_a_person(
    db_session: AsyncSession, project: Project, sent: Any, no_profile: None
) -> None:
    hook, asked = _hook(_dm("u1", "a", "hi")), asyncio.Event()

    async def slow(*_a: Any, **_k: Any) -> None:
        asked.set()
        await asyncio.sleep(30)

    with patch.object(tasks, "run_bot", slow):
        job = asyncio.create_task(tasks.process_webhook_payload({"job_try": 1}, hook, _now()))
        await asyncio.wait_for(asked.wait(), 5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await tasks.process_webhook_payload({"job_try": 2}, hook, _now())
    db_session.expire_all()
    assert await db_session.scalar(select(Lead.needs_human))


async def test_a_restart_during_a_waiting_step_asks_for_a_person(
    db_session: AsyncSession, project: Project, sent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _waiting(db_session, project, {"u1": {}})
    running = asyncio.Event()

    async def step(**_k: Any) -> None:
        running.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(tasks, "execute_from_node", step)
    job = asyncio.create_task(tasks.run_delayed_flow({}, 1))
    await asyncio.wait_for(running.wait(), 5)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    db_session.expire_all()
    assert await db_session.scalar(select(Lead.needs_human))


@pytest.mark.parametrize("text", ["price?", "hello"])
async def test_a_message_instagram_refuses_needs_a_person(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """Also the first message of an automation, which then may start again."""
    from contextlib import asynccontextmanager

    from tests.test_webhook_routing import _projects, dm

    await _projects(db_session)

    @asynccontextmanager
    async def session() -> Any:
        yield db_session

    monkeypatch.setattr(tasks, "AsyncSessionLocal", session)
    monkeypatch.setattr(tasks, "fetch_profile", AsyncMock(return_value=None))
    refuse = AsyncMock(side_effect=MetaAPIError(503, "Instagram is down"))
    monkeypatch.setattr("app.services.flow.engine.send_dm", refuse)
    monkeypatch.setattr("app.services.bot.respond.send_dm", refuse)
    entry = dm("acctB", "fan", text, "m1")
    await tasks.process_webhook_payload({}, {"object": "instagram", "entry": [entry]}, _now())
    db_session.expire_all()
    lead = await db_session.scalar(select(Lead))
    assert refuse.await_count and lead is not None and lead.needs_human
    assert await db_session.scalar(select(FlowStart)) is None
