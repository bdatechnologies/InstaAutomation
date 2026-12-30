"""The bot never tells a customer about "the knowledge"."""

from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.bot.engine import GROUNDING_RULES, answer
from app.services.bot.plain_words import say_plainly
from tests.test_bot import (  # noqa: F401 - fixtures
    GEMINI,
    _project,
    _qa,
    fake_embedder,
    gemini_key,
)


@pytest.mark.parametrize(
    ("said", "sent"),
    [
        (
            "The knowledge does not list a direct WhatsApp option, but you can use Zapier.",
            "The information I have does not list a direct WhatsApp option, but you can use Zapier.",
        ),
        ("According to our knowledge base, it is free.", "According to the information I have, it is free."),
        ("I checked the provided knowledge.", "I checked the information I have."),
        (
            "Knowledge base mein WhatsApp ka option nahi hai.",
            "Meri jaankari mein WhatsApp ka option nahi hai.",
        ),
        ("Hamari knowledge ke hisaab se free hai.", "Meri jaankari ke hisaab se free hai."),
        ("हमारी नॉलेज बेस में यह नहीं है।", "मेरी जानकारी में यह नहीं है।"),
    ],
)
def test_said_in_plain_words(said: str, sent: str) -> None:
    assert say_plainly(said, ["Connect through Zapier."]) == sent


@pytest.mark.parametrize(
    "reply",
    [
        "We share our knowledge of ads in a free course.",
        "Open the Knowledge page and press Upload.",
        "No prior knowledge is needed.",
        "Yes, delivery is free.",
    ],
)
def test_other_uses_of_the_word_stay(reply: str) -> None:
    assert say_plainly(reply, ["Delivery is free."]) == reply


def test_a_business_that_sells_a_knowledge_base_keeps_its_word() -> None:
    reply = "Upload your files to the knowledge base."
    assert say_plainly(reply, ["The Knowledge Base add-on costs Rs 99."]) == reply


async def test_the_customer_gets_the_plain_words(
    db_session: AsyncSession,
    fake_redis: fakeredis.aioredis.FakeRedis,
    gemini_key: None,  # noqa: F811
    fake_embedder: object,  # noqa: F811
) -> None:
    project = await _project(db_session, bot_threshold=0.3)
    await _qa(db_session, project, "connect tools with zapier", "Paste the Zapier webhook link.")
    slip = "The knowledge does not list WhatsApp, but Zapier can connect it [1]."
    with patch(GEMINI, new=AsyncMock(return_value=slip)):
        reply = await answer(db_session, project, [], "can I connect whatsapp with zapier tools")
    assert reply is not None and reply.source == "ai"
    assert reply.text.startswith("The information I have does not list WhatsApp")


def test_the_ai_is_told_not_to_say_it() -> None:
    assert "say it isn't listed" not in " ".join(GROUNDING_RULES.split())
    assert "Never mention" in GROUNDING_RULES
