"""WhatsApp and the bot: every message is answered once, by one voice."""

import asyncio
import time
from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.flow import Flow, FlowRun
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import whatsapp as wa
from app.services.bot.engine import BotReply
from app.services.bot.respond import run_bot
from app.workers import tasks
from tests.test_whatsapp import EVENT, SECRET, _msg, arq_pool, wa_project, wa_secret  # noqa: F401

HEADERS = {"x-whatsapp-secret": SECRET}


def _now() -> int:
    return int(time.time() * 1000)


@pytest.fixture
def sent(
    db_session: AsyncSession, fake_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """What went out on WhatsApp. The worker uses the test database, and answers one by one."""
    monkeypatch.setattr(
        tasks, "AsyncSessionLocal",
        async_sessionmaker(bind=db_session.bind, class_=AsyncSession, expire_on_commit=False),
    )
    monkeypatch.setattr(fake_redis, "lock", lambda *_a, **_k: nullcontext())
    out: list[str] = []

    async def call(_method: str, _path: str, json: Any = None, timeout: float = 30) -> Any:
        out.append(json["text"])
        return {"ok": True, "id": f"o{len(out)}"}

    with patch.object(wa, "_call", call):
        yield out


def _bot(text: str = "BOT") -> Any:
    reply = BotReply("answer", text, 0.9, "qa")
    return patch("app.services.bot.respond.answer", AsyncMock(return_value=reply))


async def _lead(db: AsyncSession, p: Project) -> Lead:
    lead = Lead(
        project_id=p.id, subscriber_id="wa:1", channel="whatsapp", last_inbound_at=_now(),
        metadata_json={"wa_chat": "1@c.us"},
    )
    db.add(lead)
    await db.commit()
    return lead


async def _needs_person(db: AsyncSession) -> bool:
    db.expire_all()
    return bool(await db.scalar(select(Lead.needs_human)))


async def test_the_bot_cannot_be_asked(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any  # noqa: F811
) -> None:
    arq_pool.enqueue_job = AsyncMock(side_effect=ConnectionError("redis"))
    assert (await api_client.post(EVENT, json=_msg(wa_project), headers=HEADERS)).status_code == 200
    assert await _needs_person(db_session)


async def test_a_message_sent_again_that_nobody_answered(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any  # noqa: F811
) -> None:
    """The API stopped after saving it. The second try must not look like "all done"."""
    db_session.add(
        Message(
            project_id=wa_project.id, subscriber_id="wa:1", role="lead", text="hi",
            mid="wamid-1", created_at_ms=_now(),
        )
    )
    await _lead(db_session, wa_project)
    await api_client.post(EVENT, json=_msg(wa_project), headers=HEADERS)
    assert await _needs_person(db_session)


async def test_a_message_sent_again_after_all_went_well(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any  # noqa: F811
) -> None:
    for _ in range(2):
        await api_client.post(EVENT, json=_msg(wa_project), headers=HEADERS)
    assert arq_pool.enqueue_job.await_count == 1
    assert not await _needs_person(db_session)


async def test_one_person_with_a_hidden_number_stays_one_contact(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any  # noqa: F811
) -> None:
    for n, number in enumerate(["919811112222", "", "55512345"]):
        await api_client.post(
            EVENT, json=_msg(wa_project, id=f"m{n}", chat="55512345@lid", number=number),
            headers=HEADERS,
        )
    leads = (await db_session.scalars(select(Lead))).all()
    assert [(x.subscriber_id, x.metadata_json["phone"]) for x in leads] == [
        ("wa:919811112222", "+919811112222")
    ]


async def test_a_photo_with_words_needs_a_person(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any  # noqa: F811
) -> None:
    text = "(Sent a photo on WhatsApp. Open WhatsApp on the phone to see it.)\n\nis this right?"
    await api_client.post(EVENT, json=_msg(wa_project, text=text), headers=HEADERS)
    arq_pool.enqueue_job.assert_not_awaited()
    assert await _needs_person(db_session)


async def test_paused_means_rules_and_automations_too(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    sent: list[str],
) -> None:
    wa_project.whatsapp_settings = {**wa_project.whatsapp_settings, "paused": True}
    wa_project.widget_settings = {"chatbot_rules": [{
        "id": "r1", "name": "hi", "trigger": "message_contains", "keywords": "prices",
        "auto_reply": "See our price list", "enabled": True,
    }]}
    graph = {
        "nodes": [
            {"id": "t", "type": "trigger", "data": {"channels": ["whatsapp"]}},
            {"id": "m", "type": "message", "data": {"text": "AUTOMATION"}},
        ],
        "edges": [{"source": "t", "target": "m"}],
    }
    db_session.add(
        Flow(
            project_id=wa_project.id, name="f", trigger_type="message_contains",
            keyword="delivery", status="published", enabled=True, draft_graph=graph,
            published_graph=graph,
        )
    )
    await db_session.commit()
    for n, text in enumerate(["your prices?", "delivery time?"]):
        await api_client.post(EVENT, json=_msg(wa_project, id=f"m{n}", text=text), headers=HEADERS)
    assert sent == []
    assert await _needs_person(db_session)


async def _waiting_step(db: AsyncSession, p: Project, node: dict[str, Any]) -> None:
    """An automation whose Wait is over: this step is next."""
    graph = {"nodes": [{"id": "n", **node}], "edges": []}
    flow = Flow(
        project_id=p.id, name="f", trigger_type="message_contains", keyword="x",
        status="published", enabled=True, draft_graph=graph, published_graph=graph,
    )
    db.add(flow)
    await _lead(db, p)  # commits, so the automation has its id
    db.add(
        Message(project_id=p.id, subscriber_id="wa:1", role="lead", text="do you deliver?",
                mid="q", created_at_ms=_now() - 60_000)
    )
    db.add(
        FlowRun(flow_id=flow.id, subscriber_id="wa:1", next_node_id="n", after_msg_id=0,
                run_at_ms=_now() - 1, status="scheduled", created_at_ms=_now() - 60_000)
    )
    await db.commit()


@pytest.mark.parametrize("paused", [True, False])
async def test_paused_stops_an_automation_that_was_waiting(
    db_session: AsyncSession, wa_project: Project, sent: list[str], paused: bool  # noqa: F811
) -> None:
    wa_project.whatsapp_settings = {**wa_project.whatsapp_settings, "paused": paused}
    await _waiting_step(db_session, wa_project, {"type": "message", "data": {"text": "LATER"}})
    await tasks.run_due_flows({})
    assert sent == ([] if paused else ["LATER"])


@pytest.mark.parametrize("steps_in", [True, False])
async def test_a_teammate_who_steps_in_while_an_automation_looks_up_the_answer(
    db_session: AsyncSession, wa_project: Project, sent: list[str], steps_in: bool  # noqa: F811
) -> None:
    await _waiting_step(db_session, wa_project, {"type": "answer", "data": {}})

    async def find(*_a: Any) -> BotReply:
        if steps_in:
            async with tasks.AsyncSessionLocal() as other:
                lead = await other.scalar(select(Lead))
                assert lead is not None
                lead.bot_paused_at = _now()
                await other.commit()
        return BotReply("answer", "BOT", 0.9, "qa")

    with patch("app.services.flow.talk.find_answer", find):
        await tasks.run_due_flows({})
    assert sent == ([] if steps_in else ["BOT"])


async def test_a_long_reply_is_refused_not_cut(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    lead = await _lead(db_session, wa_project)
    with pytest.raises(wa.WhatsAppError, match="4,000 characters"):
        await wa.send_text(db_session, wa_project, lead, "a" * 4001, _now())
    assert sent == [] and await wa.sent_today(wa_project.id, _now()) == 0


async def test_a_long_bot_answer_is_shown_as_it_was_sent(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    await _lead(db_session, wa_project)
    with _bot("word " * 1000):
        await tasks.widget_bot_reply({}, wa_project.id, "wa:1", "hello?", _now())
    assert len(sent[0]) <= 4000
    assert await db_session.scalar(select(Message.text)) == sent[0]


@pytest.mark.parametrize(
    ("error", "counted"), [(httpx.ConnectError("off"), 0), (httpx.ReadTimeout("slow"), 1)]
)
async def test_only_what_may_have_gone_out_counts_for_the_day(
    db_session: AsyncSession, wa_project: Project, wa_secret: None, fake_redis: Any,  # noqa: F811
    error: Exception, counted: int,
) -> None:
    lead = await _lead(db_session, wa_project)
    with (
        patch.object(httpx.AsyncClient, "request", AsyncMock(side_effect=error)),
        pytest.raises(wa.WhatsAppError),
    ):
        await wa.send_text(db_session, wa_project, lead, "hi", _now())
    assert await wa.sent_today(wa_project.id, _now()) == counted


async def test_quick_messages_get_one_answer(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    await _lead(db_session, wa_project)
    first_asked, go_on = asyncio.Event(), asyncio.Event()
    asked: list[str] = []
    turn = asyncio.Lock()

    async def answer(_db: Any, _p: Any, _h: Any, text: str, **_k: Any) -> BotReply:
        asked.append(text)
        first_asked.set()
        await go_on.wait()
        return BotReply("answer", f"re {len(asked)}", 0.9, "ai")

    with (
        patch("app.services.bot.respond.answer", answer),
        patch.object(tasks, "get_redis", lambda: type("R", (), {"lock": lambda *_a, **_k: turn})()),
    ):
        ask = [(wa_project.id, "wa:1", t, _now() + n) for n, t in enumerate(
            ["I ordered last week", "order 4521", "where is it?"]
        )]
        jobs = [asyncio.create_task(tasks.widget_bot_reply({}, *ask[0]))]
        await asyncio.wait_for(first_asked.wait(), 5)
        jobs += [asyncio.create_task(tasks.widget_bot_reply({}, *a)) for a in ask[1:]]
        await asyncio.sleep(0.2)
        go_on.set()
        await asyncio.gather(*jobs)
    assert asked == ["I ordered last week", "order 4521\nwhere is it?"]
    assert sent == ["re 1", "re 2"]


async def test_a_teammate_who_steps_in_while_the_bot_thinks_has_the_last_word(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    await _lead(db_session, wa_project)

    async def answer(*_a: Any, **_k: Any) -> BotReply:
        async with tasks.AsyncSessionLocal() as other:
            lead = await other.scalar(select(Lead))
            assert lead is not None
            lead.bot_paused_at = _now()
            await other.commit()
        return BotReply("answer", "BOT", 0.9, "qa")

    with patch("app.services.bot.respond.answer", answer):
        await tasks.widget_bot_reply({}, wa_project.id, "wa:1", "hello?", _now())
    assert sent == []


async def test_a_restart_while_sending_never_sends_twice(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    await _lead(db_session, wa_project)
    sending = asyncio.Event()

    async def slow(_method: str, _path: str, json: Any = None, timeout: float = 30) -> Any:
        sent.append(json["text"])
        sending.set()
        await asyncio.sleep(30)

    ask = (wa_project.id, "wa:1", "hello?", _now())
    with _bot(), patch.object(wa, "_call", slow):
        job = asyncio.create_task(tasks.widget_bot_reply({}, *ask))
        await asyncio.wait_for(sending.wait(), 5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await tasks.widget_bot_reply({}, *ask)
    assert sent == ["BOT"]
    assert await _needs_person(db_session)


async def test_a_restart_before_sending_still_answers(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    await _lead(db_session, wa_project)
    thinking = asyncio.Event()

    async def slow(*_a: Any, **_k: Any) -> None:
        thinking.set()
        await asyncio.sleep(30)

    ask = (wa_project.id, "wa:1", "hello?", _now())
    with patch("app.services.bot.respond.answer", slow):
        job = asyncio.create_task(tasks.widget_bot_reply({}, *ask))
        await asyncio.wait_for(thinking.wait(), 5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    with _bot():
        await tasks.widget_bot_reply({}, *ask)
    assert sent == ["BOT"]


async def test_two_questions_at_once_both_get_their_saved_answer(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    lead = await _lead(db_session, wa_project)
    saved = {"Do you deliver?": "Yes, in 3 days.", "Do you take cards?": "Yes, all cards."}

    async def answer(_db: Any, _p: Any, _h: Any, text: str, **_k: Any) -> BotReply:
        if text in saved:
            return BotReply("answer", saved[text], 0.9, "qa")
        return BotReply("handoff", "A teammate will reply.", 0.1, "handoff")

    questions = list(saved)
    with patch("app.services.bot.respond.answer", answer):
        await run_bot(db_session, wa_project, lead, "\n".join(questions), _now(), questions)
    assert sent == ["Yes, in 3 days.\n\nYes, all cards."]


async def test_one_answer_that_fits_them_together_leaves_no_question_out(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    """Joined together, two questions can look like just one of them."""
    lead = await _lead(db_session, wa_project)
    saved = {"Do you deliver?": "Yes, in 3 days.", "Do you take cards?": "Yes, all cards."}

    async def answer(_db: Any, _p: Any, _h: Any, text: str, **_k: Any) -> BotReply:
        if "cards" in text:
            return BotReply("answer", saved["Do you take cards?"], 0.9, "qa")
        if text in saved:
            return BotReply("answer", saved[text], 0.9, "qa")
        return BotReply("handoff", "A teammate will reply.", 0.1, "handoff")

    async def ask(*questions: str) -> str:
        await db_session.refresh(lead)
        await db_session.refresh(wa_project)
        lead.needs_human = False
        with patch("app.services.bot.respond.answer", answer):
            text = "\n".join(questions)
            await run_bot(db_session, wa_project, lead, text, _now(), list(questions))
        return sent[-1]

    assert await ask(*saved) == "Yes, in 3 days.\n\nYes, all cards."
    assert not await _needs_person(db_session)
    # One that nothing answers: a person gets it.
    assert await ask("Do you take cards?", "Is Rohan there?") == "Yes, all cards."
    assert await _needs_person(db_session)
    # Only more words for the same question.
    assert await ask("Do you take cards?", "in the Surat shop", "is it?") == "Yes, all cards."
    assert not await _needs_person(db_session)


async def test_an_error_while_answering_asks_for_a_person(
    db_session: AsyncSession, wa_project: Project, sent: list[str]  # noqa: F811
) -> None:
    await _lead(db_session, wa_project)
    with patch("app.services.bot.respond.answer", AsyncMock(side_effect=RuntimeError("boom"))):
        await tasks.widget_bot_reply({}, wa_project.id, "wa:1", "hello?", _now())
    assert await _needs_person(db_session)
