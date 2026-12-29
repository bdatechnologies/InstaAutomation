"""Which knowledge the bot reads: by the message, the one before it, and the words in it."""

from typing import Any
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services.bot.embedder import to_bytes
from app.services.bot.engine import answer, earlier_question
from app.services.bot.knowledge import Entry, WordIndex
from tests.test_bot import (  # noqa: F401 - fixtures
    GEMINI,
    NOW_MS,
    WordHashEmbedder,
    _project,
    _qa,
    fake_embedder,
    gemini_key,
)

# With a rule set, no answer is sent word for word, so Gemini is always asked.
ASKS_GEMINI: dict[str, Any] = {
    "bot_threshold": 0.0,
    "bot_guidance": [{"id": "g", "text": "Be kind.", "enabled": True}],
}
PRICING = """Plans and what they cost
Every plan has the same tools, and you can switch between them whenever you like.
Subscriptions can be cancelled anytime; access continues until the paid period ends."""


async def _article(db: AsyncSession, project: Project, text: str, **doc_kw: Any) -> None:
    doc = KnowledgeDoc(
        project_id=project.id, filename="a.md", status="ready", created_at_ms=NOW_MS, **doc_kw
    )
    db.add(doc)
    await db.flush()
    vectors = WordHashEmbedder().embed([text], "passage")
    db.add(
        KnowledgeItem(
            project_id=project.id, kind="chunk", doc_id=doc.id, text=text,
            embedding=to_bytes(vectors), updated_at_ms=NOW_MS,
        )
    )
    project.knowledge_version += 1
    await db.commit()


async def _read(
    db: AsyncSession, project: Project, text: str, before: tuple[str, ...] = (), **kw: Any
) -> str:
    """The prompt Gemini gets for `text`."""
    history = [{"role": "lead", "text": t} for t in (*before, text)]
    with patch(GEMINI, new=AsyncMock(return_value="HANDOFF")) as gen:
        await answer(db, project, history, text, **kw)
    return str(gen.call_args.kwargs["system_prompt"])


async def _others(db: AsyncSession, project: Project) -> None:
    """Enough short answers that look closer to "how do I ..." than a long article does."""
    for thing in ("logo", "page", "email", "photo", "domain", "team", "form", "report"):
        await _qa(db, project, f"how do i change my {thing}", f"Open the {thing} settings.")


@pytest.mark.parametrize("asked", ["how do i cancel my subscription", "how do i cancle my subscripton"])
async def test_a_fact_inside_a_long_article_is_found_even_misspelled(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
    asked: str,
) -> None:
    project = await _project(db_session, **ASKS_GEMINI)
    await _others(db_session, project)
    await _article(db_session, project, PRICING)
    assert "access continues until the paid period ends" in await _read(db_session, project, asked)


async def test_a_short_follow_up_is_read_with_the_message_before_it(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
) -> None:
    project = await _project(db_session, **ASKS_GEMINI)
    await _others(db_session, project)
    await _qa(db_session, project, "slack signup alerts", "Paste the webhook address.")
    alone = await _read(db_session, project, "how do i do that")
    assert "Paste the webhook address." not in alone
    after = await _read(db_session, project, "how do i do that", ("got slack signup alerts?", "hi"))
    assert "Paste the webhook address." in after


async def test_hidden_articles_are_not_found_by_their_words(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
) -> None:
    project = await _project(db_session, **ASKS_GEMINI)
    await _others(db_session, project)
    await _article(db_session, project, f"{PRICING}\nTeamsecret", internal=True)
    await _article(db_session, project, f"{PRICING}\nMembersonly", signed_in_only=True)
    asked = "how do i cancel my subscription"
    visitor = await _read(db_session, project, asked)
    assert "Teamsecret" not in visitor and "Membersonly" not in visitor
    member = await _read(db_session, project, asked, signed_in=True)
    assert "Teamsecret" not in member and "Membersonly" in member


async def test_the_message_before_never_causes_a_word_for_word_answer(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = await _project(db_session, handoff_message="A person will reply.")
    await _qa(db_session, project, "do you ship to pune", "Yes, in two days.")
    history = [{"role": "lead", "text": t} for t in ("do you ship to pune", "what about goa")]
    reply = await answer(db_session, project, history, "what about goa", use_ai=False)
    assert reply is not None and reply.text == "A person will reply."


def test_which_earlier_message_counts() -> None:
    chat = [
        {"role": "lead", "text": "can I use my own domain?"},
        {"role": "bot", "text": "Yes."},
        {"role": "lead", "text": "hello"},
        {"role": "lead", "text": "how do i set that up?"},
    ]
    assert earlier_question(chat, "how do i set that up?") == "can I use my own domain?"
    assert earlier_question(chat[-1:], "how do i set that up?") == ""
    assert earlier_question([], "x") == ""


def test_word_index_handles_hindi_short_and_empty_text() -> None:
    index = WordIndex([Entry(1, "chunk", None, "फ़नल क्या होता है"), Entry(2, "chunk", None, "Refund rules")])
    assert index.best("फ़नल क्या है")[0][0].item_id == 1
    assert index.best("refnd rules?")[0][0].item_id == 2
    assert index.best("hi") == [] and index.best("") == []
    assert WordIndex([]).best("refund") == []


def test_hinglish_question_is_also_searched_in_english() -> None:
    from app.services.bot.hinglish import in_english

    said = in_english("Aapki dukaan raat ko kitne baje band hoti hai?")
    assert "shop" in said and "what time" in said and "closed" in said and "aapki" not in said
    assert "forgot" in in_english("password bhool gaya") and "password" in in_english(
        "password bhool gaya"
    )
    assert in_english("how much is the gold plan") == ""  # nothing to turn into English
