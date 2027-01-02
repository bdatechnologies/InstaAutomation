"""Many open chats at once: one shared Redis connection, and lines that stay open."""

import asyncio
import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import inbox
from app.core import realtime
from app.core.config import get_settings
from app.core.guards import EndOnTime
from app.core.redis import inbox_lead_channel, publish_inbox_event
from app.models.lead import Lead
from app.models.project import Project


class FakeSocket:
    def __init__(self) -> None:
        self.gone = asyncio.Event()

    async def receive(self) -> dict[str, str]:
        await self.gone.wait()
        return {"type": "websocket.disconnect"}


class Browser:
    """One open chat: what it was sent, and a way to close it."""

    def __init__(self, channel: str, slow: bool = False) -> None:
        self.socket, self.got = FakeSocket(), []  # type: tuple[FakeSocket, list[Any]]
        self.slow = slow
        self.task = asyncio.create_task(
            realtime.relay_channel(self.socket, channel, self._forward)  # type: ignore[arg-type]
        )

    async def _forward(self, event: dict[str, Any]) -> None:
        if self.slow:
            await asyncio.sleep(60)
        self.got.append(event)

    async def close(self) -> None:
        self.socket.gone.set()
        await asyncio.wait_for(self.task, 5)


async def _until(check: Any) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


async def _opened(*channels: str, slow: bool = False) -> list[Browser]:
    browsers = [Browser(c, slow) for c in channels]
    await _until(
        lambda: realtime._hub is not None
        and sum(len(q) for q in realtime._hub._listeners.values()) >= len(browsers)
    )
    return browsers


async def test_every_chat_shares_one_connection_and_gets_only_its_own_messages(
    monkeypatch: pytest.MonkeyPatch, fake_redis: Any
) -> None:
    made = 0
    real = fake_redis.pubsub

    def counted(*a: Any, **k: Any) -> Any:
        nonlocal made
        made += 1
        return real(*a, **k)

    monkeypatch.setattr(fake_redis, "pubsub", counted)
    browsers = await _opened(*(inbox_lead_channel(1, f"web:{i}") for i in range(200)))
    for i in range(200):
        await publish_inbox_event(1, f"web:{i}", "message.created", {"role": "bot", "text": str(i)})
    await _until(lambda: all(b.got for b in browsers))
    assert made == 1
    assert [[e["data"]["text"] for e in b.got] for b in browsers] == [[str(i)] for i in range(200)]
    for b in browsers:
        await b.close()
    assert realtime._hub is not None and realtime._hub._listeners == {}
    await realtime.close_hub()


async def test_two_tabs_on_one_chat_and_closing_one_keeps_the_other() -> None:
    channel = inbox_lead_channel(1, "web:a")
    first, second = await _opened(channel, channel)
    await first.close()
    await publish_inbox_event(1, "web:a", "message.created", {"role": "bot", "text": "hi"})
    await _until(lambda: second.got)
    assert first.got == []
    again = Browser(channel)
    await _until(lambda: len(realtime._hub._listeners[channel]) == 2)  # type: ignore[union-attr]
    await second.close()
    await publish_inbox_event(1, "web:a", "message.created", {"role": "bot", "text": "back"})
    await _until(lambda: again.got)
    await again.close()
    await realtime.close_hub()


async def test_losing_redis_lets_every_browser_reconnect() -> None:
    browsers = await _opened("c1", "c2")
    old = realtime._hub
    assert old is not None

    async def broken(*_a: Any, **_k: Any) -> None:
        raise ConnectionError("gone")

    old._pubsub.get_message = broken
    await old.redis.publish("c1", json.dumps({"type": "x"}))  # wakes the reader
    await asyncio.gather(*(asyncio.wait_for(b.task, 5) for b in browsers))  # they end
    (new,) = await _opened("c1")
    assert realtime._hub is not old
    await realtime._hub.redis.publish("c1", json.dumps({"type": "y"}))  # type: ignore[union-attr]
    await _until(lambda: new.got)
    await new.close()
    await realtime.close_hub()


async def test_one_stuck_browser_is_cut_off_and_others_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(realtime, "_MAX_WAITING", 5)
    (stuck,) = await _opened("c", slow=True)
    fine = Browser("c")
    await _until(lambda: len(realtime._hub._listeners["c"]) == 2)  # type: ignore[union-attr]
    for i in range(20):
        await realtime._hub.redis.publish("c", json.dumps({"n": i}))  # type: ignore[union-attr]
        await _until(lambda n=i: len(fine.got) == n + 1)
    (queue,) = [q for q in realtime._hub._listeners["c"] if q.qsize()]  # type: ignore[union-attr]
    assert queue.qsize() == 6  # five waiting, then "reconnect"; it doesn't grow for ever
    await stuck.close()
    await fine.close()
    await realtime.close_hub()


async def _sent(pieces: list[dict[str, Any]], size: str | None) -> list[tuple[bytes, bool]]:
    out: list[dict[str, Any]] = []
    headers = [] if size is None else [(b"content-length", size.encode())]

    async def app(_scope: Any, _receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        for piece in pieces:
            await send({"type": "http.response.body", **piece})

    async def send(message: Any) -> None:
        out.append(message)

    await EndOnTime(app)({"type": "http"}, None, send)  # type: ignore[arg-type]
    return [(m["body"], m.get("more_body", False)) for m in out[1:]]


async def test_an_answer_ends_with_its_last_byte() -> None:
    late_end = {"body": b"", "more_body": False}
    more = {"more_body": True}
    assert await _sent([{"body": b"hello", **more}, late_end], "5") == [(b"hello", False)]
    assert await _sent([{"body": b"he", **more}, {"body": b"llo", **more}, late_end], "5") == [
        (b"he", True),
        (b"llo", False),
    ]
    # A stream says no size, and an answer to HEAD has a size but no body: both stay as they are.
    assert await _sent([{"body": b"a", **more}, late_end], None) == [(b"a", True), (b"", False)]
    assert await _sent([late_end], "5") == [(b"", False)]


async def test_two_teammates_pausing_one_chat_keeps_the_bot_quiet(
    api_client: AsyncClient,
    db_session: AsyncSession,
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[Any] = []

    async def tell(_pid: int, _sid: str, kind: str, data: Any) -> None:
        told.append((kind, data))

    monkeypatch.setattr(inbox, "publish_inbox_event", tell)
    db_session.add(Lead(project_id=project.id, subscriber_id="web:v9", channel="web"))
    await db_session.commit()
    who = get_settings()
    api_client.headers["X-Project-Id"] = str(project.id)
    await api_client.post(
        "/api/auth/login", json={"username": who.ADMIN_USERNAME, "password": who.ADMIN_PASSWORD}
    )
    url = "/api/inbox/threads/web:v9/toggle-pause"
    for want, now in [(True, "paused"), (True, "paused"), (False, "active"), (False, "active")]:
        r = await api_client.post(url, json={"paused": want})
        assert r.json() == {"status": now}
    assert told[0] == ("lead.updated", {"status": "paused"})
    # A tab opened before the update sends nothing: it still flips.
    assert (await api_client.post(url)).json() == {"status": "paused"}
    assert (await api_client.post(url)).json() == {"status": "active"}
    assert (await api_client.post(url, json={"paused": None})).status_code == 422


async def test_a_page_also_hears_the_visitors_other_chats() -> None:
    main, other = inbox_lead_channel(1, "web:a"), inbox_lead_channel(1, "web:b")
    socket, got = FakeSocket(), {"main": [], "other": []}  # type: tuple[FakeSocket, dict[str, list[Any]]]

    async def to_main(event: dict[str, Any]) -> None:
        got["main"].append(event)

    async def to_other(event: dict[str, Any]) -> None:
        got["other"].append(event)

    task = asyncio.create_task(
        realtime.relay_channel(socket, main, to_main, [(other, to_other)])  # type: ignore[arg-type]
    )
    await _until(lambda: realtime._hub is not None and len(realtime._hub._listeners) == 2)
    await publish_inbox_event(1, "web:b", "message.created", {"role": "bot", "text": "b"})
    await publish_inbox_event(1, "web:a", "message.created", {"role": "bot", "text": "a"})
    await _until(lambda: got["main"] and got["other"])
    assert [e["data"]["text"] for e in got["main"] + got["other"]] == ["a", "b"]
    socket.gone.set()
    await asyncio.wait_for(task, 5)
    assert realtime._hub is not None and realtime._hub._listeners == {}
    await realtime.close_hub()
