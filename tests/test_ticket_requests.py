"""Asking for a ticket in plain words opens the form, whether the team is online or not."""

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis.aioredis
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.widget import _ticket_left
from app.models.knowledge import BotMiss
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.models.ticket import Ticket
from app.services import tickets as svc
from app.services.bot import ticket_flow
from app.services.bot.respond import run_bot
from app.services.bot.ticket_words import asks_for_ticket, only_asks_for_ticket
from tests.test_tickets import NOW, _post, _visitor, arq_pool, shop

__all__ = ["arq_pool", "shop"]


@pytest.mark.parametrize(
    "text",
    [
        "I want to raise a ticket",
        "raise a ticket",
        "Raise ticket pls!",
        "ticket",
        "I need a ticket",
        "can you create a support ticket for me?",
        "How do I raise a ticket?",
        "where can I raise a ticket",
        "I can\u2019t raise a ticket",
        "I don't know how to raise a ticket",
        "open a new ticket",
        "I want to file a complaint",
        "ticket raise karo",
        "mujhe ticket banana hai",
        "ek ticket chahiye",
        "Raise a tickt",
        "I want to complain",
    ],
)
def test_only_a_request(text: str) -> None:
    assert asks_for_ticket(text) and only_asks_for_ticket(text)


@pytest.mark.parametrize(
    "text",
    [
        "create a ticket please, my payment failed",
        "My payment did not go through, raise a ticket",
        "login is broken please open a ticket",
        "payment fail ho gaya, ticket bana do",
    ],
)
def test_a_request_with_the_problem(text: str) -> None:
    assert asks_for_ticket(text) and not only_asks_for_ticket(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello",
        "where is my ticket",
        "what is the status of the ticket I raised?",
        "I can't open the ticket you sent",
        "is my ticket open?",
        "please don't raise a ticket",
        "did you raise a ticket for my refund?",
        "if I raise a ticket, how long does it take?",
        "I need a ticket for the show on Friday",
        "how do I create a ticket in Jira",
        "create ticket price list",
        "how many tickets do I get",
        "I already have a ticket",
        "TKT-10042",
        "customers complain about this a lot",
    ],
)
def test_not_a_request(text: str) -> None:
    assert not asks_for_ticket(text)


@pytest.fixture
def no_ai() -> Iterator[AsyncMock]:
    with patch("app.services.bot.respond.answer", new=AsyncMock(return_value=None)) as answer:
        yield answer


async def _last(db: AsyncSession) -> Message:
    msg = await db.scalar(select(Message).order_by(Message.id.desc()).limit(1))
    assert msg is not None
    return msg


@pytest.mark.parametrize("online", [True, False])
async def test_asking_opens_the_form_and_saves_the_problem(
    api_client: AsyncClient,
    db_session: AsyncSession,
    shop: Project,
    arq_pool: MagicMock,
    fake_redis: fakeredis.aioredis.FakeRedis,
    no_ai: AsyncMock,
    online: bool,
) -> None:
    if online:
        await svc.mark_online(shop.id, "admin|1")
    text = "I want to raise a ticket"
    token = await _visitor(api_client, text)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    await run_bot(db_session, shop, lead, text, NOW)

    msg = await _last(db_session)
    assert msg.text == ticket_flow.FORM_REPLY
    assert msg.attachments == [{**ticket_flow.RAISE_BUTTONS, "open": True, "ask": True}]
    assert lead.needs_human is True
    no_ai.assert_not_awaited()  # instant, and no AI question used up
    assert await db_session.scalar(select(BotMiss)) is None  # not an unanswered question

    form = {"token": token, "email": "a@b.co", "phone": "9876543210"}
    resp = await _post(
        api_client, "/api/widget/ticket", {**form, "problem": " The app shows a white page "}
    )
    assert resp.status_code == 200
    ticket = await db_session.scalar(select(Ticket))
    assert ticket is not None and ticket.subject == "The app shows a white page"
    said = await db_session.scalars(
        select(Message.text).where(Message.role == "lead").order_by(Message.id)
    )
    assert list(said) == [text, "The app shows a white page"]  # the team reads it in the chat

    # Pressed twice: nothing is said or opened again.
    again = await _post(api_client, "/api/widget/ticket", {**form, "problem": "Again"})
    assert again.json()["existing"] is True
    await run_bot(db_session, shop, lead, "raise a ticket", NOW + 1000)
    assert (await _last(db_session)).text == ticket_flow.active_reply(ticket)


async def test_the_problem_said_before_becomes_the_subject(
    api_client: AsyncClient,
    db_session: AsyncSession,
    shop: Project,
    arq_pool: MagicMock,
    no_ai: AsyncMock,
) -> None:
    token = await _visitor(api_client, "my refund never came")
    await _post(api_client, "/api/widget/messages", {"token": token, "text": "raise a ticket"})
    resp = await _post(
        api_client, "/api/widget/ticket", {"token": token, "email": "a@b.co", "phone": "9876543210"}
    )
    assert resp.status_code == 200
    ticket = await db_session.scalar(select(Ticket))
    assert ticket is not None and ticket.subject == "my refund never came"


async def test_works_while_a_teammate_has_the_chat(
    db_session: AsyncSession, shop: Project, no_ai: AsyncMock
) -> None:
    lead = Lead(project_id=shop.id, subscriber_id="web:v9", channel="web", bot_paused_at=NOW)
    db_session.add(lead)
    await db_session.commit()
    # Talking to the teammate: the bot stays out, even when a ticket is mentioned.
    await run_bot(db_session, shop, lead, "should you open a ticket, or is it fixed?", NOW + 500)
    assert await db_session.scalar(select(Message)) is None
    # A plain request opens the form: the teammate may be gone by now.
    await run_bot(db_session, shop, lead, "raise a ticket", NOW + 1000)
    assert (await _last(db_session)).text == ticket_flow.FORM_REPLY
    assert lead.bot_paused_at == NOW  # and the bot still stays out of the rest


async def test_chat_closed_while_the_form_was_open_comes_back(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project, arq_pool: MagicMock
) -> None:
    token = await _visitor(api_client)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    lead.conversation_status = "closed"
    await db_session.commit()
    form = {"token": token, "email": "a@b.co", "phone": "9876543210", "problem": "Still broken"}
    assert (await _post(api_client, "/api/widget/ticket", form)).status_code == 200
    await db_session.refresh(lead)
    assert lead.conversation_status == "open"


async def test_blocked_visitor_cannot_raise_one(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project, arq_pool: MagicMock
) -> None:
    token = await _visitor(api_client)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    lead.status = "blocked"
    await db_session.commit()
    form = {"token": token, "email": "a@b.co", "phone": "9876543210", "problem": "Hi"}
    assert (await _post(api_client, "/api/widget/ticket", form)).status_code == 400
    assert await db_session.scalar(select(Ticket)) is None


async def test_a_welcome_rule_does_not_swallow_the_request(
    api_client: AsyncClient, shop: Project, arq_pool: MagicMock
) -> None:
    with patch(
        "app.api.routes.widget.apply_chatbot_rules",
        new=AsyncMock(side_effect=lambda *a, **k: {"skip_ai": k["trigger"] == "first_message"}),
    ):
        await _visitor(api_client, "I want to raise a ticket")
        arq_pool.enqueue_job.assert_awaited_once()
        arq_pool.enqueue_job.reset_mock()
        await _visitor(api_client, "hello")
        arq_pool.enqueue_job.assert_not_awaited()


async def test_what_the_visitor_sees_after_a_ticket_is_deleted(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project, arq_pool: MagicMock
) -> None:
    token = await _visitor(api_client)
    form = {"token": token, "email": "a@b.co", "phone": "9876543210", "problem": "One"}
    await _post(api_client, "/api/widget/ticket", form)
    ticket = await db_session.scalar(select(Ticket))
    assert ticket is not None
    sub = ticket.subscriber_id
    left = await _ticket_left(db_session, shop.id, sub)
    assert left is not None and left["status"] == "open"
    await db_session.delete(ticket)
    await db_session.commit()
    assert await _ticket_left(db_session, shop.id, sub) is None
    # And a new one can be raised.
    again = await _post(api_client, "/api/widget/ticket", {**form, "problem": "Two"})
    assert again.status_code == 200 and again.json()["existing"] is False
