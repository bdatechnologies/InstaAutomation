"""Automations with several editors, impatient customers, odd cards and years of runs."""

import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.flow import Flow, FlowLog, FlowRun, FlowSend
from app.models.lead import Lead
from app.models.project import Project
from app.services.chatbot_rules import merge_rules
from app.services.flow import chat, history, talk
from app.services.flow.engine import execute_from_node
from app.services.flow.graph import MAX_CARDS, clean_graph, endless, web_link, whole
from app.workers import tasks
from tests.test_chat_flows import NOW, _bot, _graph, _msg, _say, _setup
from tests.test_flow_history import _login

F = "/api/flows"
WAIT = {"id": "w", "type": "delay", "data": {"seconds": 5}}
MENU = [{"id": "a", "title": "Pricing"}, {"id": "b", "title": "Support"}]


@pytest.fixture
async def boss(api_client: AsyncClient, project: Project) -> AsyncClient:
    await _login(api_client, project)
    return api_client


async def _make(boss: AsyncClient, graph: dict[str, Any], **more: Any) -> int:
    body = {
        "name": "Prices", "trigger_type": "message_contains", "keyword": "price",
        "draft_graph": graph, **more,
    }
    r = await boss.post(F, json=body)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _simple(text: str = "Hi") -> dict[str, Any]:
    return _graph([_msg("m", text)], [("t", "next", "m")], channels=["web"])


# --- drafts, live settings and two editors ------------------------------------------------------


async def test_a_draft_changes_nothing_live_until_publish(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    i = await _make(boss, _simple("Old"))
    assert (await boss.post(f"{F}/{i}/publish")).status_code == 200
    change = {"keyword": "cost", "trigger_type": "first_message", "draft_graph": _simple("New")}
    assert (await boss.patch(f"{F}/{i}", json=change)).status_code == 200
    flow = await db_session.get(Flow, i)
    assert flow is not None
    assert (flow.keyword, flow.trigger_type) == ("price", "message_contains")
    seen = (await boss.get(f"{F}/{i}")).json()
    assert (seen["keyword"], seen["live"]["keyword"]) == ("cost", "price")
    assert "settings" not in seen["draft_graph"]

    assert (await boss.post(f"{F}/{i}/publish")).status_code == 200
    await db_session.refresh(flow)
    assert (flow.keyword, flow.trigger_type) == ("cost", "first_message")
    assert flow.published_graph["nodes"][1]["data"]["text"] == "New"
    assert set(flow.published_graph) == {"nodes", "edges"}


async def test_a_teammates_newer_draft_is_not_overwritten(boss: AsyncClient) -> None:
    i = await _make(boss, _simple())
    rev = (await boss.get(f"{F}/{i}")).json()["rev"]
    first = await boss.patch(f"{F}/{i}", json={"draft_graph": _simple("Asha"), "seen_rev": rev})
    assert first.json()["rev"] == rev + 1
    late = await boss.patch(f"{F}/{i}", json={"draft_graph": _simple("Ravi"), "seen_rev": rev})
    assert late.status_code == 409
    assert (await boss.post(f"{F}/{i}/publish?seen_rev={rev}")).status_code == 409
    # A new name is no new draft, so nobody else's screen goes out of date.
    named = await boss.patch(f"{F}/{i}", json={"name": "Costs"})
    assert named.json()["rev"] == rev + 1
    kept = (await boss.get(f"{F}/{i}")).json()
    assert kept["draft_graph"]["nodes"][1]["data"]["text"] == "Asha"


async def test_it_needs_words_to_look_for(boss: AsyncClient) -> None:
    i = await _make(boss, _simple(), keyword=" , ")
    r = await boss.post(f"{F}/{i}/publish")
    assert r.status_code == 400 and "words to look for" in r.json()["detail"]
    await boss.patch(f"{F}/{i}", json={"trigger_type": "first_message"})
    assert (await boss.post(f"{F}/{i}/publish")).status_code == 200


@pytest.mark.parametrize(
    "bad",
    [
        {"name": ""}, {"name": "n" * 257}, {"trigger_type": "boom"}, {"keyword": "k" * 513},
        {"media_id": "9" * 129}, {"public_replies": ["x" * 2201]},
        {"draft_graph": {"nodes": "no"}}, {"draft_graph": {"nodes": [None]}},
        {"draft_graph": {"nodes": [{"type": "message"}]}},
        {"draft_graph": {"nodes": [{"id": "a", "type": "rocket"}]}},
        {"draft_graph": {"nodes": [_msg("a", ""), _msg("a", "")]}},
        {"draft_graph": {"nodes": [_msg(f"m{n}", "") for n in range(MAX_CARDS + 1)]}},
    ],
)  # fmt: skip
async def test_strange_input_is_refused(boss: AsyncClient, bad: dict[str, Any]) -> None:
    i = await _make(boss, _simple())
    assert (await boss.patch(f"{F}/{i}", json=bad)).status_code in (400, 422)
    assert (await boss.get(F)).status_code == 200


def test_lines_to_a_missing_card_are_left_out() -> None:
    graph = _graph([_msg("m", "Hi")], [("t", "next", "m"), ("m", "next", "gone")])
    assert [e["target"] for e in clean_graph(graph)["edges"]] == ["m"]


def test_rules_of_two_people_are_both_kept() -> None:
    a, b, c = ({"id": x, "keywords": x} for x in "abc")
    changed = {**a, "keywords": "new"}
    assert merge_rules([a, b, c], [a, b], [changed, b]) == [changed, b, c]  # c: a teammate's
    assert merge_rules([a], [a, b], [a, b]) == [a]  # b: deleted by a teammate
    assert merge_rules([changed, b], [a, b], [a]) == [changed]  # I deleted b, they changed a


# --- circles, limits and links ------------------------------------------------------------------


def test_only_a_circle_nobody_can_stop_is_endless() -> None:
    lines = [("t", "next", "m"), ("m", "next", "w"), ("w", "next", "m")]
    assert endless(_graph([_msg("m", "Hi"), WAIT], lines))
    assert not endless(_graph([_msg("m", "Hi"), WAIT], lines[:2]))
    menu = [("t", "next", "m"), ("m", "a", "w"), ("w", "next", "m")]
    assert not endless(_graph([_msg("m", "Menu", quickReplies=MENU), WAIT], menu))
    ask = {"id": "q", "type": "ask", "data": {}}
    assert not endless(_graph([ask, WAIT], [("q", "next", "w"), ("w", "next", "q")]))
    assert endless(_graph([ask, WAIT], [("q", "no", "w"), ("w", "next", "q")]))
    check = {"id": "c", "type": "condition", "data": {}}
    assert not endless(_graph([check, WAIT], [("c", "no", "w"), ("w", "next", "c")]))


async def test_a_circle_is_not_published(boss: AsyncClient) -> None:
    lines = [("t", "next", "m"), ("m", "next", "w"), ("w", "next", "m")]
    i = await _make(boss, _graph([_msg("m", "Hi"), WAIT], lines, channels=["web"]))
    r = await boss.post(f"{F}/{i}/publish")
    assert r.status_code == 400 and "circle" in r.json()["detail"]


@pytest.mark.parametrize(
    ("typed", "used"),
    [("abc", 60), (-5, 1), (1.5, 1), ("90", 90), (9e30, 100), (None, 60), (float("nan"), 60)],
)
def test_any_number_typed_is_safe(typed: Any, used: int) -> None:
    assert whole(typed, 60, 1, 100) == used


@pytest.mark.parametrize(
    ("typed", "used"),
    [
        ("https://shop.com/a", "https://shop.com/a"), ("shop.com", "https://shop.com"),
        ("mailto:a@b.co", "mailto:a@b.co"), ("javascript:alert(1)", None),
        ("data:text/html,x", None), ("hello", None),
    ],
)  # fmt: skip
def test_only_safe_button_links(typed: str, used: str | None) -> None:
    assert web_link(typed) == used


# --- customers ----------------------------------------------------------------------------------


async def test_a_choice_tapped_twice_is_answered_once(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    graph = _graph(
        [_msg("m", "Menu", quickReplies=MENU), _msg("p", "Rs 5")],
        [("t", "next", "m"), ("m", "a", "p")],
    )
    p, lead, _ = await _setup(db_session, graph)
    await _say(db_session, p, lead, "price")
    stale = dict(lead.metadata_json["flow_wait"])
    assert await _say(db_session, p, lead, "Pricing", NOW + 1)
    assert (await _bot(db_session))[-1] == "Rs 5"
    # The second tap read the chat before the first one was done with it.
    assert not await talk.still_waiting(db_session, lead, stale)
    assert (await _bot(db_session)).count("Rs 5") == 1


async def test_an_answer_sent_twice_is_taken_once(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    ask = {"id": "q", "type": "ask", "data": {"text": "Email?", "save": "email"}}
    p, lead, flow = await _setup(db_session, _graph([ask], [("t", "next", "q")]))
    await _say(db_session, p, lead, "price")
    waiting = dict(lead.metadata_json["flow_wait"])
    args = (db_session, p, lead, flow, waiting, "asha@example.com")
    assert await talk.take_answer(*args) == "next"
    assert await talk.take_answer(*args) == "twice"


async def test_messages_do_not_read_the_cards_of_every_automation(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead, flow = await _setup(db_session, _simple("Yes"))
    for n in range(30):
        db_session.add(
            Flow(project_id=p.id, name=f"f{n}", trigger_type="message_contains",
                 keyword=f"word{n}", status="published", enabled=True,
                 draft_graph=_simple(), published_graph=_simple())
        )  # fmt: skip
    await db_session.commit()
    chat._picked.clear()
    assert await _say(db_session, p, lead, "price")
    assert set(chat._picked) == {flow.id}


# --- after a Wait -------------------------------------------------------------------------------


@pytest.fixture
def worker_db(db_session: AsyncSession) -> AsyncGenerator[None, None]:
    @asynccontextmanager
    async def session() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    with patch.object(tasks, "AsyncSessionLocal", session):
        yield


async def _wait_over(db: AsyncSession) -> None:
    run = await db.scalar(select(FlowRun).where(FlowRun.status == "scheduled"))
    assert run is not None
    await tasks.run_delayed_flow({}, run.id)


async def _last(db: AsyncSession) -> tuple[str, str]:
    log = await db.scalar(select(FlowLog).order_by(FlowLog.id.desc()).limit(1))
    assert log is not None
    return log.status, log.text


AFTER = _graph([_msg("m", "One"), WAIT, _msg("n", "Two")],
               [("t", "next", "m"), ("m", "next", "w"), ("w", "next", "n")])  # fmt: skip


async def test_switched_off_during_a_wait(
    db_session: AsyncSession, fake_redis: Any, worker_db: None
) -> None:
    p, lead, flow = await _setup(db_session, AFTER)
    await _say(db_session, p, lead, "price")
    flow.enabled = False
    await db_session.commit()
    await _wait_over(db_session)
    assert await _bot(db_session) == ["One"]
    assert await _last(db_session) == ("stop", history.PAUSED)


async def test_paused_and_switched_on_again(
    boss: AsyncClient, db_session: AsyncSession, fake_redis: Any
) -> None:
    menu = [_msg("m", "Menu", quickReplies=MENU), _msg("p", "Rs 5")]
    graph = _graph(menu, [("t", "next", "m"), ("m", "a", "p")], repeat=True)
    p, lead, flow = await _setup(db_session, graph)
    boss.headers["X-Project-Id"] = str(p.id)
    assert await _say(db_session, p, lead, "price")
    assert (await boss.patch(f"{F}/{flow.id}", json={"enabled": False})).status_code == 200
    # Someone in the middle of it: their choice goes to the bot, and the history says why.
    assert not await _say(db_session, p, lead, "Pricing", NOW + 5_000)
    assert await _last(db_session) == ("stop", history.PAUSED)
    assert not await _say(db_session, p, lead, "price", NOW + 10_000)  # and it doesn't start
    assert await _bot(db_session) == ["Menu"]
    listed = (await boss.get(F)).json()[0]
    assert (listed["status"], listed["enabled"]) == ("published", False)

    await boss.patch(f"{F}/{flow.id}", json={"enabled": True})
    assert await _say(db_session, p, lead, "price", NOW + 15_000)
    assert await _bot(db_session) == ["Menu", "Menu"]


async def test_a_button_of_a_paused_automation_does_nothing(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    graph = _graph([_msg("m", "Menu", buttons=MENU), _msg("p", "Rs 5")], [("m", "a", "p")])
    p, lead, flow = await _setup(
        db_session, graph, channel="instagram", ig_token="tok", ig_user_id="me"
    )
    schedule = AsyncMock()
    tap = (db_session, p, lead, f"FLOW:{flow.id}:m:a", schedule)
    with patch.object(tasks, "execute_from_node", AsyncMock()) as go_on:
        flow.enabled = False
        assert not await tasks._continue_from_button(*tap)
        go_on.assert_not_awaited()
        flow.enabled = True
        assert await tasks._continue_from_button(*tap)
        go_on.assert_awaited_once()


async def test_the_next_step_was_removed_during_a_wait(
    db_session: AsyncSession, fake_redis: Any, worker_db: None
) -> None:
    p, lead, flow = await _setup(db_session, AFTER)
    await _say(db_session, p, lead, "price")
    flow.published_graph = _simple()
    await db_session.commit()
    await _wait_over(db_session)
    status, text = await _last(db_session)
    assert status == "stop" and "removed" in text


async def test_a_circle_with_a_check_stops_without_an_answer(
    db_session: AsyncSession, fake_redis: Any, worker_db: None
) -> None:
    p, lead, flow = await _setup(db_session, AFTER)
    await _say(db_session, p, lead, "price")
    db_session.add_all(
        FlowSend(flow_id=flow.id, node_id="m", subscriber_id=lead.subscriber_id,
                 status="sent", created_at_ms=NOW + 5)
        for _ in range(tasks.MAX_UNANSWERED)
    )  # fmt: skip
    await db_session.commit()
    await _wait_over(db_session)
    assert await _bot(db_session) == ["One"]
    status, text = await _last(db_session)
    assert status == "stop" and "without an answer" in text


async def test_an_error_after_a_wait_is_told_and_a_person_looks(
    db_session: AsyncSession, fake_redis: Any, worker_db: None
) -> None:
    p, lead, _ = await _setup(db_session, AFTER)
    await _say(db_session, p, lead, "price")
    with patch.object(tasks, "execute_from_node", side_effect=RuntimeError("boom")):
        await _wait_over(db_session)
    assert (await _last(db_session))[0] == "error"
    await db_session.refresh(lead)
    assert lead.needs_human


async def test_forty_steps_in_a_row_are_fine(db_session: AsyncSession, fake_redis: Any) -> None:
    tags = [
        {"id": f"s{n}", "type": "action", "data": {"action": "set_stage", "value": f"s{n}"}}
        for n in range(40)
    ]
    lines = [(f"s{n}", "next", f"s{n + 1}") for n in range(39)] + [("s39", "next", "m")]
    p, lead, flow = await _setup(db_session, _graph([*tags, _msg("m", "Done")], lines))
    await execute_from_node(db_session, flow, lead, "s0", None, None)
    assert await _bot(db_session) == ["Done"]


# --- years of runs ------------------------------------------------------------------------------


async def test_history_reads_only_the_newest_lines(
    db_session: AsyncSession, fake_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history, "LINES_AT_ONCE", 10)
    monkeypatch.setattr(history, "RUNS_PER_PAGE", 4)
    p, lead, flow = await _setup(db_session, _simple())
    now = int(time.time() * 1000)
    for n in range(60):  # 20 people, 3 lines each, mixed up
        db_session.add(
            FlowLog(flow_id=flow.id, subscriber_id=f"p{n % 20}", started_at_ms=1, node_id="m",
                    kind="message", status="error" if n % 20 == 7 else "ok", text="x",
                    created_at_ms=now)
        )  # fmt: skip
        await db_session.flush()
    await db_session.commit()
    pages, before = [], None
    while True:
        page = await history.runs(db_session, flow, before=before)
        pages += [r["subscriber_id"] for r in page["runs"]]
        if (before := page["next"]) is None:
            break
    assert pages == [f"p{n}" for n in range(19, -1, -1)]  # each once, newest first
    bad = await history.runs(db_session, flow, problems=True)
    assert [r["subscriber_id"] for r in bad["runs"]] == ["p7"] and bad["next"] is None

    asked: list[str] = []
    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", lambda *a: asked.append(a[2]))
    await history.runs(db_session, flow)
    assert not any("GROUP BY" in q for q in asked)


async def test_old_timers_are_forgotten_with_the_history(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    _, lead, flow = await _setup(db_session, _simple())
    for status, at in (("done", 1), ("scheduled", 1), ("done", int(time.time() * 1000))):
        db_session.add(
            FlowRun(flow_id=flow.id, subscriber_id=lead.subscriber_id, next_node_id="m",
                    run_at_ms=at, status=status, created_at_ms=1)
        )  # fmt: skip
    await db_session.commit()
    await history.prune(db_session)
    assert await db_session.scalar(select(func.count()).select_from(FlowRun)) == 2
    assert await db_session.scalar(select(func.count()).select_from(Lead)) == 1
