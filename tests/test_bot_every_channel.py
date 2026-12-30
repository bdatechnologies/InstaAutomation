"""The bot answers from the Knowledge on every channel, with or without AI, until a person pauses
that one chat in the Inbox (or a teammate takes it over). Then it is the team's turn."""

import time
from contextlib import asynccontextmanager, nullcontext
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import email_channel as mail
from app.services import email_inbox
from app.workers import tasks
from tests.test_ai_switches import asked_google  # noqa: F401 - fixture
from tests.test_bot import _project, _qa, fake_embedder, gemini_key  # noqa: F401 - fixtures

QUESTION = "do you deliver"
ANSWER = "Yes, we deliver in 2 days."
SITE = {"Origin": "https://shop.in"}
CHANNELS = ["web", "instagram", "whatsapp", "email"]  # Telegram is switched off in the app


class Shop:
    """One project with every channel connected, and one customer per channel."""

    def __init__(self, client: AsyncClient, db: AsyncSession, project: Project) -> None:
        self.client, self.db, self.project = client, db, project
        self.token = ""
        self.n = 0

    async def ask(self, channel: str, text: str = QUESTION) -> None:
        """A customer's message, through the same door as in real life."""
        self.n += 1
        p = self.project
        if channel == "web":
            if not self.token:
                res = await self.client.post("/api/widget/k9/session", json={}, headers=SITE)
                self.token = res.json()["token"]
            body = {"token": self.token, "text": text}
            res = await self.client.post("/api/widget/messages", json=body, headers=SITE)
            assert res.status_code == 200, res.text
        elif channel == "instagram":
            now = int(time.time() * 1000)
            event = {"sender": {"id": "fan"}, "recipient": {"id": "acct"}, "timestamp": now,
                     "message": {"mid": f"ig{self.n}", "text": text}}
            payload = {"object": "instagram", "entry": [{"id": "acct", "messaging": [event]}]}
            await tasks.process_webhook_payload({}, payload, now)
        elif channel == "email":
            parsed = mail.InboundEmail(
                message_id=f"<m{self.n}@x>", from_email="asha@gmail.com", from_name="Asha",
                subject="Question", text=text, in_reply_to="", references=[],
                attachments=[], automated=False,
            )
            on = bool((p.email_settings or {}).get("bot_enabled"))
            await email_inbox.import_email(self.db, p, parsed, bot_on=on)
        else:
            body = {"type": "message", "project_id": p.id, "id": f"{channel}{self.n}",
                    "chat": "919811112222@c.us", "number": "919811112222", "name": "Asha", "text": text,
                    "from_me": False}
            res = await self.client.post(
                f"/api/internal/{channel}/event", json=body, headers={f"x-{channel}-secret": "s"}
            )
            assert res.status_code == 200, res.text

    async def lead(self, channel: str) -> Lead:
        lead = await self.db.scalar(select(Lead).where(Lead.channel == channel))
        assert lead is not None
        await self.db.refresh(lead)
        return lead

    async def said(self) -> list[str]:
        rows = await self.db.scalars(
            select(Message.text).where(Message.role == "bot").order_by(Message.id)
        )
        return list(rows)


@pytest.fixture
async def shop(
    api_client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> Shop:
    linked = {"status": "linked", "self_number": "919800000000",
              "linked_at_ms": int(time.time() * 1000)}
    project = await _project(
        db_session, ig_user_id="acct", ai_chatbot=False, widget_key="k9",
        widget_origins=["https://shop.in"], whatsapp_settings=linked, telegram_settings=linked,
        email_address="help@shop.in", email_settings={"bot_enabled": True, "status": "connected"},
    )
    await _qa(db_session, project, QUESTION, ANSWER)

    @asynccontextmanager
    async def session():  # type: ignore[no-untyped-def]
        yield db_session

    async def run_now(job: str, *args: Any, **_kw: Any) -> None:
        if job == "widget_bot_reply":
            await tasks.widget_bot_reply({}, *args)

    monkeypatch.setattr(tasks, "AsyncSessionLocal", session)
    # The pretend Redis can't run the lock's script; one test asks one question at a time anyway.
    monkeypatch.setattr(fake_redis, "lock", lambda *_a, **_k: nullcontext())
    monkeypatch.setattr(tasks, "fetch_profile", AsyncMock(return_value=None))
    for path in ("app.services.bot.respond.send_dm", "app.services.whatsapp.send_text",
                 "app.services.telegram.send_text", "app.services.email_inbox.send_email_reply"):
        monkeypatch.setattr(path, AsyncMock(side_effect=[f"{path}{i}" for i in range(9)]))
    for name in ("WHATSAPP_SERVICE_SECRET", "TELEGRAM_SERVICE_SECRET"):
        monkeypatch.setattr(get_settings(), name, "s")
    pool = MagicMock()
    pool.enqueue_job = AsyncMock(side_effect=run_now)
    transport: Any = api_client._transport
    transport.app.state.arq = pool
    return Shop(api_client, db_session, project)


@pytest.mark.parametrize("ai", [False, True])
@pytest.mark.parametrize("channel", CHANNELS)
async def test_knowledge_is_answered_until_the_chat_is_paused(
    shop: Shop, channel: str, ai: bool, asked_google: list[str]  # noqa: F811
) -> None:
    shop.project.ai_chatbot = ai
    await shop.db.commit()
    await shop.ask(channel)
    said = await shop.said()
    assert len(said) == 1 and said[0].startswith(ANSWER)
    assert asked_google == []
    lead = await shop.lead(channel)
    assert lead.needs_human is False

    lead.status = "paused"  # the robot button in the Inbox
    await shop.db.commit()
    await shop.ask(channel)
    assert len(await shop.said()) == 1
    assert (await shop.lead(channel)).needs_human is True

    lead.status = "active"
    lead.needs_human = False
    await shop.db.commit()
    await shop.ask(channel)
    assert len(await shop.said()) == 2


@pytest.mark.parametrize("channel", CHANNELS)
async def test_quiet_after_a_teammate_replies(shop: Shop, channel: str) -> None:
    await shop.ask(channel)
    lead = await shop.lead(channel)
    lead.bot_paused_at = int(time.time() * 1000)
    await shop.db.commit()
    await shop.ask(channel)
    assert len(await shop.said()) == 1
    assert (await shop.lead(channel)).needs_human is True


@pytest.mark.parametrize("channel", CHANNELS)
async def test_not_in_the_knowledge_goes_to_the_team_without_google(
    shop: Shop, channel: str, asked_google: list[str]  # noqa: F811
) -> None:
    await shop.ask(channel, "can I bring my elephant on board")
    assert (await shop.lead(channel)).needs_human is True
    assert ANSWER not in " ".join(await shop.said()) and asked_google == []


@pytest.mark.parametrize("channel", ["whatsapp", "email"])
async def test_a_channel_with_its_own_bot_off_waits_for_the_team(shop: Shop, channel: str) -> None:
    field = f"{channel}_settings"
    setattr(shop.project, field, {**getattr(shop.project, field), "bot_enabled": False})
    await shop.db.commit()
    await shop.ask(channel)
    assert await shop.said() == []
    assert (await shop.lead(channel)).needs_human is True


@pytest.mark.parametrize("status", ["paused", "blocked"])
async def test_paused_just_after_the_question_still_stops_the_answer(
    shop: Shop, status: str
) -> None:
    lead = Lead(project_id=shop.project.id, subscriber_id="web:x", channel="web", status=status)
    shop.db.add(lead)
    await shop.db.commit()
    now = int(time.time() * 1000)
    await tasks.widget_bot_reply({}, shop.project.id, "web:x", QUESTION, now)
    assert await shop.said() == []
    await shop.db.refresh(lead)
    assert lead.needs_human is (status == "paused")
