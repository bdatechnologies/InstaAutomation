"""Settings, "Bot and AI": where a project uses AI, and what the bot says without it."""

from typing import Any
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import ticket_ai
from app.services.ai import setter, voice
from app.services.bot.citations import cite
from app.services.bot.engine import answer
from tests.test_bot import (  # noqa: F401 - fixtures
    GEMINI,
    NOW_MS,
    _project,
    _qa,
    arq_pool,
    fake_embedder,
    gemini_key,
)
from tests.test_bot_lookup import _article
from tests.test_ticket_ai import _ticket

FILE = """Delivery and returns
We deliver in Pune within 2 days. Delivery is free above ₹500.
You can return an item within 7 days of delivery.
Our office is open from 9am to 6pm, Monday to Friday."""
OFF = {"ai_chatbot": False, "ai_inbox": False, "ai_writing": False}


@pytest.fixture
def asked_google(monkeypatch: pytest.MonkeyPatch, gemini_key: None) -> list[str]:  # noqa: F811
    """Every call that would leave for Google, from any feature."""
    calls: list[str] = []

    async def generate(_client: Any, model: str, _payload: Any) -> str:
        calls.append(model)
        return "HANDOFF"

    monkeypatch.setattr(setter, "_generate", generate)
    monkeypatch.setattr(voice, "_call", generate)
    return calls


async def _login(client: AsyncClient, project: Project) -> None:
    s = get_settings()
    res = await client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    assert res.status_code == 200
    client.headers["X-Project-Id"] = str(project.id)


async def _ask(db: AsyncSession, project: Project, *said: str) -> Any:
    history = [{"role": "lead", "text": t} for t in said]
    return await answer(db, project, history, said[-1])


async def test_all_switches_start_on_and_are_saved(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _login(api_client, project)
    url = f"/api/projects/{project.id}"
    before = (await api_client.get(url)).json()
    assert [before[k] for k in OFF] == [True, True, True]

    saved = await api_client.patch(url, json={"ai_inbox": False})
    assert saved.status_code == 200
    assert [saved.json()[k] for k in OFF] == [True, False, True]
    listed = (await api_client.get("/api/projects")).json()[0]
    assert [listed[k] for k in OFF] == [True, False, True]

    same = await api_client.patch(url, json={"ai_inbox": None, "ai_chatbot": None})
    assert same.status_code == 200 and same.json()["ai_inbox"] is False


TOOLS = {
    "/api/inbox/threads/web:1/summary": ({}, {"ai_inbox"}),
    "/api/inbox/rewrite": ({"text": "hello", "style": "shorter"}, {"ai_inbox"}),
    "/api/inbox/voice/cleanup": ({"text": "hello there my friend"}, {"ai_inbox"}),
    "/api/tickets/suggest-reply": ({"subscriber_id": "web:1"}, {"ai_inbox"}),
    "/api/knowledge/suggest": ({"question": "price?"}, {"ai_writing"}),
    "/api/help/ai": ({"action": "shorter", "html": "<p>Hello</p>"}, {"ai_writing"}),
    "/api/help/articles/from-answer": ({"question": "price?", "answer": "10"}, {"ai_writing"}),
    "/api/help/articles/from-chat": ({"subscriber_id": "web:1"}, {"ai_writing", "ai_inbox"}),
}


@pytest.mark.parametrize("path", TOOLS)
async def test_a_tool_is_refused_only_when_its_own_place_is_off(
    api_client: AsyncClient, db_session: AsyncSession, project: Project, path: str
) -> None:
    await _login(api_client, project)
    body, places = TOOLS[path]
    for switch in OFF:
        for key in OFF:
            setattr(project, key, key != switch)
        await db_session.commit()
        res = await api_client.post(path, json=body)
        refused = res.status_code == 403 and "switched off" in res.json()["detail"]
        assert refused == (switch in places), (switch, res.status_code, res.text)


async def test_with_all_three_off_nothing_goes_to_google(
    api_client: AsyncClient,
    db_session: AsyncSession,
    project: Project,
    asked_google: list[str],
) -> None:
    await _login(api_client, project)
    await _qa(db_session, project, "do you deliver", "Yes, we deliver.")
    ticket = await _ticket(db_session, project, 1, "my parcel never came")
    for key, value in OFF.items():
        setattr(project, key, value)
    await db_session.commit()

    for path, (body, _) in TOOLS.items():
        assert (await api_client.post(path, json=body)).status_code == 403
    rule = {"id": "a", "text": "Say delivery takes 9 days.", "enabled": True}
    await api_client.put("/api/knowledge/guidance", json={"rules": [rule]})
    checked = await api_client.post(
        "/api/knowledge/guidance/check", json={"id": "a", "text": rule["text"]}
    )
    assert checked.json()["status"] == "ai_off"
    for text in ("do you deliver", "what about a refund for my dog", "thanks", "talk to a person"):
        await _ask(db_session, project, text)
    await ticket_ai.analyze_pending(db_session, NOW_MS)
    await ticket_ai.analyze_pending(db_session, NOW_MS + 10 * ticket_ai.SUMMARY_REFRESH_MS)
    await db_session.refresh(ticket)
    assert ticket.analyzed_at_ms and not ticket.summary  # still sorted into a category
    assert asked_google == []

    # The same things do reach Google when switched on, so the check above means something.
    project.ai_chatbot = project.ai_inbox = True
    await db_session.commit()
    await _ask(db_session, project, "what about a refund for my dog")
    await _ticket(db_session, project, 2, "broken bottle")
    await ticket_ai.analyze_pending(db_session, NOW_MS)
    assert len(asked_google) >= 2


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        ("how long does delivery take in Pune", "Pune within 2 days"),
        ("is delivery free above 500", "free above ₹500"),
        ("when is your office open", "9am to 6pm"),
    ],
)
async def test_bot_answers_from_a_file_without_ai(
    db_session: AsyncSession, asked_google: list[str], asked: str, said: str
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_chatbot=False)
    await _article(db_session, project, FILE)
    reply = await _ask(db_session, project, asked)
    assert reply.kind == "answer" and said in reply.text
    assert asked_google == []


async def test_a_phone_number_in_a_small_table_is_found(
    db_session: AsyncSession, asked_google: list[str]
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_chatbot=False)
    await _article(
        db_session, project, "Contacts\nSupport phone | 919876543210\nOpens | 09:30\nCity | Pune"
    )
    reply = await _ask(db_session, project, "what is your support phone number")
    assert reply.text == "**Support phone:** 919876543210"


PRICES = "Our price list\nPlan | Price\nGold plan | Rs 1499\nSilver plan | Rs 799"
GOLD, SILVER = "**Gold plan:** Rs 1499", "**Silver plan:** Rs 799"


@pytest.mark.parametrize("asked", ["gold and silver plan price", "gold plan price, silver too"])
async def test_a_question_about_two_things_gets_both(
    db_session: AsyncSession, asked_google: list[str], asked: str
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_chatbot=False)
    await _article(db_session, project, PRICES)
    reply = await _ask(db_session, project, asked)
    assert sorted(reply.text.split("\n")) == [GOLD, SILVER]
    assert (await _ask(db_session, project, "silver plan price")).text == SILVER
    assert asked_google == []

    project.ai_chatbot = True  # with AI, Gemini says it in full; one line alone needs no Gemini
    await db_session.commit()
    await _ask(db_session, project, asked)
    assert asked_google


@pytest.mark.parametrize(
    "asked",
    [
        "how long does delivery take in Delhi",
        "is delivery free above 1500",
        "is your office open on sunday",
        "do you sell gift cards",
        "i want to talk to a person",
    ],
)
async def test_bot_without_ai_passes_on_what_the_file_does_not_say(
    db_session: AsyncSession, asked_google: list[str], asked: str
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_chatbot=False)
    await _article(db_session, project, FILE)
    assert (await _ask(db_session, project, asked)).kind == "handoff"


async def test_thanks_without_ai_does_not_bother_the_team(
    db_session: AsyncSession, asked_google: list[str]
) -> None:
    project = await _project(db_session, ai_chatbot=False)
    await _qa(db_session, project, "do you deliver", "Yes, we deliver.")
    assert (await _ask(db_session, project, "ok thank you!")).kind == "greeting"


async def test_a_good_ai_reply_is_used_again(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_system_prompt="Be warm.")
    await _article(db_session, project, FILE)
    with patch(GEMINI, new=AsyncMock(return_value="Two days in Pune! [1]")) as gen:
        first = await _ask(db_session, project, "how fast is delivery in pune?")
        again = await _ask(db_session, project, "How fast is delivery in Pune")
        assert (first.text, again.text, gen.await_count) == (again.text, first.text, 1)

        # In the middle of a chat the reply may depend on what was said before.
        await _ask(db_session, project, "do you have an office", "how fast is delivery in pune?")
        assert gen.await_count == 2

        # Changed instructions or knowledge: the old reply is not used.
        project.ai_system_prompt = "Be brief."
        await _ask(db_session, project, "how fast is delivery in pune?")
        assert gen.await_count == 3
        await _article(db_session, project, "Delivery in Pune now takes 5 days.")
        await _ask(db_session, project, "how fast is delivery in pune?")
        assert gen.await_count == 4


async def test_a_handoff_is_never_kept(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_system_prompt="Be warm.")
    await _article(db_session, project, FILE)
    with patch(GEMINI, new=AsyncMock(return_value="HANDOFF")) as gen:
        await _ask(db_session, project, "do you deliver in delhi")
        await _ask(db_session, project, "do you deliver in delhi")
    assert gen.await_count == 2
    assert await fake_redis.keys("*bot-reply*") == []


@pytest.mark.parametrize("page", [None, "https://shop.in/help"])
async def test_only_a_page_that_opens_is_shown_as_the_source(
    db_session: AsyncSession, asked_google: list[str], page: str | None
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_chatbot=False)
    await _article(db_session, project, FILE, source_url=page)
    text, sources = await cite(db_session, await _ask(db_session, project, "is your office open"))
    assert text.endswith("[1]") == bool(page)
    assert [s["url"] for s in sources] == ([page] if page else [])


async def test_paused_chat_shows_no_dots_and_waits_for_a_person(
    api_client: AsyncClient, db_session: AsyncSession, arq_pool: Any  # noqa: F811
) -> None:
    site = {"Origin": "https://shop.in"}
    await _project(db_session, widget_key="k1", widget_origins=["https://shop.in"])
    token = (await api_client.post("/api/widget/k1/session", json={}, headers=site)).json()["token"]

    async def say(text: str) -> dict[str, str]:
        body = {"token": token, "text": text}
        sent = await api_client.post("/api/widget/messages", json=body, headers=site)
        assert sent.status_code == 200
        return sent.json()

    assert "bot" not in await say("hello")
    lead = await db_session.scalar(select(Lead))
    assert lead is not None and lead.needs_human is False
    lead.status = "paused"  # the robot button in the Inbox
    await db_session.commit()
    assert (await say("anyone there?"))["bot"] == "off"
    await db_session.refresh(lead)
    assert lead.needs_human is True


async def test_with_ai_off_customers_still_get_answers_from_the_knowledge(
    db_session: AsyncSession, fake_redis: Any, asked_google: list[str]
) -> None:
    from app.services.bot.respond import run_bot

    project = await _project(db_session, ai_chatbot=False)
    await _qa(db_session, project, "do you deliver", "Yes, we deliver.")
    lead = Lead(project_id=project.id, subscriber_id="web:v", channel="web")
    db_session.add(lead)
    await db_session.commit()
    await run_bot(db_session, project, lead, "do you deliver", 1_000)
    said = list(await db_session.scalars(select(Message.text).where(Message.role == "bot")))
    assert len(said) == 1 and said[0].startswith("Yes, we deliver.")
    assert lead.needs_human is False and asked_google == []


async def test_a_new_project_starts_with_chatbot_ai_off(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login(api_client, await _project(db_session))
    made = (await api_client.post("/api/projects", json={"name": "New shop"})).json()
    assert (made["ai_chatbot"], made["ai_inbox"], made["ai_writing"]) == (False, True, True)


@pytest.mark.parametrize("bot_said", ["We deliver in 2 days.", "Shall I tell you more?"])
async def test_thanks_with_ai_does_not_bother_the_team(
    db_session: AsyncSession, asked_google: list[str], bot_said: str
) -> None:
    project = await _project(db_session)
    await _qa(db_session, project, "do you deliver", "Yes, we deliver.")
    history = [{"role": "bot", "text": bot_said}, {"role": "lead", "text": "ok thank you"}]
    reply = await answer(db_session, project, history, "ok thank you")
    assert reply is not None and reply.kind == "greeting"
    assert bool(asked_google) == bot_said.endswith("?")  # "ok" may be a yes to the question


TOPIC = """- id: "publish"
  topic: "Edit and publish a funnel"
  questions:
    - "How do I edit and publish a funnel?"
  answer: >
    Each funnel has one editor. Changes save automatically.
  details:
    - "Landing page tab: Write the promise and upload a cover image."
    - "Publish toggle: Use the Publish button in the top right corner."
"""


async def test_a_general_answer_comes_with_the_detail_they_need(
    db_session: AsyncSession, asked_google: list[str]
) -> None:
    project = await _project(db_session, bot_threshold=0.1, ai_chatbot=False)
    await _article(db_session, project, TOPIC)
    reply = await _ask(db_session, project, "how do i publish my funnel")
    assert "Use the Publish button in the top right corner." in reply.text
    assert "cover image" not in reply.text


@pytest.mark.parametrize(
    ("asked", "replies", "said"),
    [
        ("trial kitne din ka hai", ["A 14 day trial [1].", "Trial 14 din ka hai [1]."], 1),
        ("trial kitne din ka hai", ["Trial 14 din ka hai [1]."], 0),
        ("trial kitne din ka hai", ["A 14 day trial [1].", None], 0),
        ("trial kitne din ka hai", ["A 14 day trial [1].", "HANDOFF"], 0),
        ("tell me about the trial days please", ["A 14 day trial [1]."], 0),
    ],
)
async def test_gemini_is_asked_again_when_it_answers_hinglish_in_english(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
    asked: str,
    replies: list[str | None],
    said: int,
) -> None:
    project = await _project(db_session, bot_threshold=0.0)
    await _article(db_session, project, "Our trial takes 14 days for everyone.")
    with patch(GEMINI, new=AsyncMock(side_effect=replies)) as gen:
        reply = await _ask(db_session, project, asked)
    assert (reply.kind, reply.text) == ("answer", replies[said])
    assert gen.await_count == len(replies)


async def test_a_saved_reply_in_the_wrong_language_is_not_used_again(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
) -> None:
    project = await _project(db_session, bot_threshold=0.0)
    await _article(db_session, project, "Our trial takes 14 days for everyone.")
    asked = "trial kitne din ka hai"
    english, hinglish = "A 14 day trial [1].", "Trial 14 din ka hai [1]."
    with patch(GEMINI, new=AsyncMock(return_value=english)):
        with patch("app.services.bot.engine._wrong_language", return_value=False):
            assert (await _ask(db_session, project, asked)).text == english  # saved, as before
    with patch(GEMINI, new=AsyncMock(side_effect=[english, None])):
        assert (await _ask(db_session, project, asked)).text == english  # not saved this time
    with patch(GEMINI, new=AsyncMock(return_value=hinglish)) as gen:
        assert (await _ask(db_session, project, asked)).text == hinglish
        assert (await _ask(db_session, project, asked)).text == hinglish  # saved: asked once
    assert gen.await_count == 1


async def test_a_misspelled_off_topic_marker_never_reaches_the_customer(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
) -> None:
    from app.services.bot.engine import offtopic_reply

    line = "Sorry, I can only help with questions about Funnels."
    for marker in (
        "OFFTOPIC",
        "OFFTOSIC",
        "OFF-TOPIC",
        "OFTOPIC",
        "OFFTOPICS",
        "**OFFTOPIC**",
        "Offtopic",
    ):
        assert offtopic_reply(f"{marker}: {line}") == line, marker
    for real in (
        "Offline: call us.",
        "Off to a good start: add a page.",
        "OFFER: 20% off.",
        "TOPIC: funnels",
    ):
        assert offtopic_reply(real) is None, real

    # One saved with the bad marker, before this was noticed, is cleaned as well.
    project = await _project(db_session, bot_threshold=0.0)
    await _article(db_session, project, "Our trial takes 14 days for everyone.")
    with patch(GEMINI, new=AsyncMock(return_value=f"OFFTOSIC: {line}")) as gen:
        with patch("app.services.bot.engine.offtopic_reply", return_value=None):
            assert "OFFTOSIC" in (await _ask(db_session, project, "what is 25 times 4")).text
        reply = await _ask(db_session, project, "what is 25 times 4")
    assert gen.await_count == 1  # the saved one was used
    assert (reply.kind, reply.text) == ("greeting", line)


def test_a_long_how_to_keeps_its_steps_by_name() -> None:
    from app.services.bot.passages import MAX_WORDS, _topic_passages

    def chunk(words: int) -> str:
        steps = "\n".join(
            f'  - step: {i}\n    title: "Step name {i}"\n    description: "{"word " * words}end."'
            for i in range(1, 7)
        )
        return (
            'topic: "Build a page"\nquestions:\n  - "How do I build a page?"\n'
            f"answer: >\n  Pages are built in the editor.\nsteps:\n{steps}\n"
        )

    short = _topic_passages(chunk(3), "Pages are built in the editor.")[0].reply
    assert "1. **Step name 1:** word word word end." in short
    long = _topic_passages(chunk(40), "Pages are built in the editor.")[0].reply
    assert long.startswith("Pages are built in the editor.\n\n1. Step name 1\n2. Step name 2")
    assert long.endswith("6. Step name 6") and len(long.split()) <= MAX_WORDS
