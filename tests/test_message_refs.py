"""Pins, stars, quotes and jumps only accept real messages of the chat, and never break it."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.message import Message
from tests.test_chat_access import _login, _setup

CHAT = "/api/inbox/threads/web:billing"
TOO_BIG = (2**31, 10**30)


@pytest.mark.parametrize("number", [*TOO_BIG, 0, -1])
async def test_impossible_message_numbers_are_refused(
    api_client: AsyncClient, db_session: AsyncSession, number: int
) -> None:
    await _setup(api_client, db_session)
    for path, body in (
        ("pins", {"message_id": number}),
        ("stars", {"message_id": number}),
        ("reply", {"text": "hi", "reply_to_id": number}),
    ):
        assert (await api_client.post(f"{CHAT}/{path}", json=body)).status_code == 422
    assert (await api_client.get(f"{CHAT}/around?message_id={number}")).status_code == 422


async def test_impossible_times_and_pages_are_refused(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _setup(api_client, db_session)
    for query in ("around?ts_ms=-1", f"around?ts_ms={10**30}"):
        assert (await api_client.get(f"{CHAT}/{query}")).status_code == 422
    assert (await api_client.get(f"{CHAT}?before_id={10**30}")).status_code == 422
    assert (await api_client.get(f"{CHAT}/around?ts_ms=1")).status_code == 200


@pytest.mark.parametrize("ref", ["msg:" + "9" * 40, "msg:9999999999", "msg:²", "msg:0", "nothing"])
async def test_a_made_up_quote_is_not_kept(
    api_client: AsyncClient, db_session: AsyncSession, ref: str
) -> None:
    await _setup(api_client, db_session)
    sent = await api_client.post(f"{CHAT}/reply", json={"text": "hi", "reply_to_mid": ref})
    assert sent.status_code == 200
    kept = await db_session.scalar(select(Message.reply_to_mid).where(Message.text == "hi"))
    assert kept is None


@pytest.mark.parametrize("ref", ["msg:" + "9" * 40, "msg:9999999999", "msg:²"])
async def test_a_chat_with_a_broken_quote_opens(
    api_client: AsyncClient, db_session: AsyncSession, ref: str
) -> None:
    """Such quotes could be saved before, and then nobody could open the chat."""
    project, _ = await _setup(api_client, db_session)
    db_session.add(Message(project_id=project.id, subscriber_id="web:billing", role="agent",
                           text="old", reply_to_mid=ref, created_at_ms=2000))
    await db_session.commit()
    for path in (CHAT, f"{CHAT}/around?ts_ms=1"):
        opened = await api_client.get(path)
        assert opened.status_code == 200
        assert "old" in opened.text


async def test_quotes_and_pins_stay_inside_the_chat(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _setup(api_client, db_session)
    ids = {m.subscriber_id: m.id for m in (await db_session.scalars(select(Message))).all()}
    await _login(api_client, "tara")
    hidden = ids["web:delivery"]
    for path in ("pins", "stars"):
        refused = await api_client.post(f"{CHAT}/{path}", json={"message_id": hidden})
        assert refused.status_code == 404
    assert (await api_client.get(f"{CHAT}/around?message_id={hidden}")).status_code == 404
    await api_client.post(f"{CHAT}/reply", json={"text": "a", "reply_to_id": hidden})
    await api_client.post(f"{CHAT}/reply", json={"text": "b", "reply_to_id": ids["web:billing"]})
    messages = {m["text"]: m for m in (await api_client.get(CHAT)).json()["messages"]}
    assert not messages["a"].get("reply_to")
    assert messages["b"]["reply_to"]["id"] == ids["web:billing"]
