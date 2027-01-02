"""How often the bot answers one person, the limits on the Channels cards, and the "storage almost full" warning."""

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import acquire_dm_rate_slot, dms_this_hour
from app.models.lead import Lead
from app.models.message import Message
from app.models.notification import Notification
from app.models.project import Project
from app.models.team import ProjectMember, TeamUser
from app.services import bot_limits
from app.services.bot.engine import BotReply
from app.services.bot.respond import run_bot
from app.services.media import storage_watch
from app.workers import tasks
from tests.test_chat_flows import _bot, _graph, _msg, _say, _setup

NOW = int(time.time() * 1000)
PDF = BotReply("answer", "It costs 10.", 1.0, "qa")


async def _chat(db: AsyncSession, channel: str = "web", who: str = "1", **project: Any) -> tuple[Project, Lead]:
    p = Project(name="Shop", **project)
    db.add(p)
    await db.flush()
    lead = Lead(project_id=p.id, subscriber_id=f"{channel}:{who}", channel=channel, last_inbound_at=NOW)
    db.add(lead)
    await db.commit()
    return p, lead


async def _ask(db: AsyncSession, p: Project, lead: Lead, times: int, text: str = "price?") -> int:
    """How often the bot looked for an answer."""
    with patch("app.services.bot.respond.answer", new=AsyncMock(return_value=PDF)) as answer:
        for _ in range(times):
            lead.last_inbound_at = (lead.last_inbound_at or NOW) + 1  # each is a new message
            await run_bot(db, p, lead, text, NOW)
    return answer.await_count


async def _notes(db: AsyncSession, lead: Lead) -> list[str]:
    await db.refresh(lead)
    return [n["text"] for n in (lead.metadata_json or {}).get("notes") or []]


async def _login(client: AsyncClient, project_id: int) -> None:
    s = get_settings()
    await client.post("/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD})
    client.headers["X-Project-Id"] = str(project_id)


async def test_the_bot_stops_once_says_who_answers_and_tells_the_team(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 3})
    assert await _ask(db_session, p, lead, 8) == 3
    said = await _bot(db_session)
    assert len(said) == 4  # three answers, and one line that a person reads it
    await db_session.refresh(lead)
    assert lead.needs_human
    assert await _notes(db_session, lead) == ["The bot stopped here: it reached its limit of 3 answers an hour"]
    state = await bot_limits.state(p, lead)
    assert state and state["used"] == 3 and state["limit"] == 3 and state["why"] == "person"
    assert 3500 < state["resets_in_s"] <= 3600
    assert await bot_limits.reached_lately(p.id, "web") == 1


async def test_someone_else_and_other_projects_are_not_affected(db_session: AsyncSession, fake_redis: Any) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 1})
    await _ask(db_session, p, lead, 3)
    other = Lead(project_id=p.id, subscriber_id="web:2", channel="web")
    db_session.add(other)
    await db_session.commit()
    assert await _ask(db_session, p, other, 1) == 1
    p2, lead2 = await _chat(db_session)
    assert await _ask(db_session, p2, lead2, 1) == 1


async def test_a_new_website_chat_is_the_same_person(db_session: AsyncSession, fake_redis: Any) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 2})
    lead.metadata_json = {"person": "asha"}
    again = Lead(project_id=p.id, subscriber_id="web:2", channel="web", metadata_json={"person": "asha"})
    db_session.add(again)
    await db_session.commit()
    assert await _ask(db_session, p, lead, 2) == 2
    assert await _ask(db_session, p, again, 2) == 0


async def test_it_answers_again_after_an_hour_a_higher_limit_or_a_teammates_word(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 1})
    assert await _ask(db_session, p, lead, 2) == 1
    p.limits = {"web_person_hour": 2}
    assert await bot_limits.state(p, lead) is None
    assert await _ask(db_session, p, lead, 2) == 1
    await bot_limits.let_it_answer(p, lead)
    assert await bot_limits.state(p, lead) is None
    assert await _ask(db_session, p, lead, 3) == 2
    for key in await fake_redis.keys("*botcap:used*"):
        await fake_redis.delete(key)  # the hour is over
    assert await _ask(db_session, p, lead, 1) == 1


async def test_many_messages_at_the_same_moment_do_not_slip_through(fake_redis: Any) -> None:
    p = Project(id=9, name="Shop", limits={"whatsapp_person_hour": 3})
    lead = Lead(project_id=9, subscriber_id="wa:1", channel="whatsapp")
    got = await asyncio.gather(*(bot_limits.take(p, lead) for _ in range(20)))
    assert sum(got) == 3
    slots = await asyncio.gather(*(acquire_dm_rate_slot(9, 3) for _ in range(20)))
    assert sum(slots) == 3
    assert await dms_this_hour(9) == 3


async def test_asking_for_a_ticket_still_works_at_the_limit(db_session: AsyncSession, fake_redis: Any) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 1})
    await _ask(db_session, p, lead, 2)
    before = len(await _bot(db_session))
    await _ask(db_session, p, lead, 1, "I want to raise a ticket")
    assert len(await _bot(db_session)) == before + 1  # the form


async def test_automations_count_too_but_nobody_is_cut_off_in_the_middle(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    menu = _graph(
        [_msg("a", "Pick", quickReplies=[{"id": "x", "title": "One"}]), _msg("b", "First"), _msg("c", "Second")],
        [("t", "next", "a"), ("a", "x", "b"), ("b", "next", "c")],
        repeat=True,
    )
    p, lead, _ = await _setup(db_session, menu, limits={"web_person_hour": 1})
    assert await _say(db_session, p, lead, "price", NOW)
    assert await _say(db_session, p, lead, "One", NOW + 5000)  # a tap in the middle goes on
    assert await _bot(db_session) == ["Pick", "First", "Second"]
    # Asked again: stopped, and neither the simple rules nor the bot answer instead.
    assert await _say(db_session, p, lead, "price", NOW + 10_000)
    said = await _bot(db_session)
    assert len(said) == 4 and "First" not in said[3] and "Pick" not in said[3]
    await db_session.refresh(lead)
    assert lead.needs_human


async def test_an_automation_after_a_ticket_or_without_a_message_is_not_stopped(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    graph = _graph([_msg("a", "Thanks for the ticket")], [("t", "next", "a")])
    p, lead, _ = await _setup(
        db_session, graph, trigger="ticket_raised", keyword=None, limits={"web_person_hour": 1}
    )
    await _ask(db_session, p, lead, 1)
    await _say(db_session, p, lead, "", trigger="ticket_raised")
    assert (await _bot(db_session))[-1] == "Thanks for the ticket"


async def test_a_rule_that_answers_counts(db_session: AsyncSession, fake_redis: Any) -> None:
    rule = {
        "id": "r1", "name": "Hours", "enabled": True, "trigger": "message_contains", "channel": "both",
        "keywords": "hours", "match_mode": "any", "auto_reply": "9 to 5",
    }
    p, lead = await _chat(
        db_session, limits={"web_person_hour": 1}, widget_settings={"chatbot_rules": [rule]}
    )
    await _ask(db_session, p, lead, 1)
    await _say(db_session, p, lead, "hours")
    assert "9 to 5" not in await _bot(db_session)
    await db_session.refresh(lead)
    assert lead.needs_human


async def test_a_stopped_automation_or_rule_still_comes_later(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    rule = {
        "id": "r1", "name": "Hours", "enabled": True, "trigger": "message_contains", "channel": "both",
        "keywords": "hours", "match_mode": "any", "auto_reply": "9 to 5",
    }
    graph = _graph([_msg("a", "The price list")], [("t", "next", "a")])  # once per person
    p, lead, _ = await _setup(
        db_session, graph, limits={"web_person_hour": 1}, widget_settings={"chatbot_rules": [rule]}
    )
    await _ask(db_session, p, lead, 1)
    await _say(db_session, p, lead, "price", NOW + 5000)
    await _say(db_session, p, lead, "hours", NOW + 6000)
    said = await _bot(db_session)
    assert "The price list" not in said and "9 to 5" not in said
    await bot_limits.let_it_answer(p, lead)
    await _say(db_session, p, lead, "price", NOW + 9000)
    await bot_limits.let_it_answer(p, lead)
    await _say(db_session, p, lead, "hours", NOW + 12_000)
    assert (await _bot(db_session))[-2:] == ["The price list", "9 to 5"]


async def test_a_welcome_and_a_keyword_reply_to_one_message_count_once(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    rules = [
        {"id": "w", "name": "Hi", "enabled": True, "trigger": "first_message", "channel": "both",
         "keywords": "", "match_mode": "any", "auto_reply": "Welcome"},
        {"id": "h", "name": "Hours", "enabled": True, "trigger": "message_contains", "channel": "both",
         "keywords": "hours", "match_mode": "any", "auto_reply": "9 to 5"},
    ]
    p, lead = await _chat(
        db_session, limits={"web_person_hour": 1}, widget_settings={"chatbot_rules": rules}
    )
    await _say(db_session, p, lead, "hours", NOW, trigger="first_message")
    await _say(db_session, p, lead, "hours", NOW)
    assert await _bot(db_session) == ["Welcome", "9 to 5"]


async def test_an_automation_that_waits_first_counts_too(db_session: AsyncSession, fake_redis: Any) -> None:
    graph = _graph(
        [{"id": "w", "type": "delay", "data": {"delaySeconds": 60}}, _msg("a", "Later")],
        [("t", "next", "w"), ("w", "next", "a")],
    )
    p, lead, _ = await _setup(db_session, graph, limits={"web_person_hour": 1})
    await _say(db_session, p, lead, "price")
    assert not await bot_limits.take(p, Lead(project_id=p.id, subscriber_id="web:1", channel="web"))


async def test_website_ticket_buttons_cannot_be_pressed_for_ever(
    api_client: AsyncClient, db_session: AsyncSession, fake_redis: Any
) -> None:
    p, _ = await _chat(db_session, widget_key="key9", widget_origins=["https://s.co"], limits={"web_person_hour": 2})
    api_client.headers["Origin"] = "https://s.co"
    token = (await api_client.post("/api/widget/key9/session", json={"token": None})).json()["token"]
    await api_client.post("/api/widget/messages", json={"token": token, "text": "hi"})
    for _ in range(8):
        db_session.expunge_all()  # each press is its own request
        res = await api_client.post("/api/widget/action", json={"token": token, "action": "no_ticket"})
        assert res.status_code == 200
    assert len(await _bot(db_session)) == 5  # twice the limit, and who answers


async def test_after_a_teammate_wrote_asking_for_a_ticket_has_an_end(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 1}, )
    lead.bot_paused_at = NOW
    await db_session.commit()
    await _ask(db_session, p, lead, 6, "raise a ticket")
    assert len(await _bot(db_session)) == 2


async def test_clearing_the_browser_again_and_again_has_an_end(fake_redis: Any) -> None:
    p = Project(id=9, name="Shop", limits={"web_person_hour": 1})
    people = [
        Lead(project_id=9, subscriber_id=f"web:{i}", channel="web", metadata_json={"ip": "1.2.3.4"})
        for i in range(12)
    ]
    assert [await bot_limits.take(p, one) for one in people] == [True] * 10 + [False] * 2
    other = Lead(project_id=9, subscriber_id="web:x", channel="web", metadata_json={"ip": "5.6.7.8"})
    assert await bot_limits.take(p, other)
    inside = [
        Lead(project_id=9, subscriber_id=f"web:p{i}", channel="web", metadata_json={"ip": "172.20.0.1"})
        for i in range(12)
    ]
    assert all([await bot_limits.take(p, one) for one in inside])  # the server's own proxy


async def test_emails_count_only_when_they_are_sent(db_session: AsyncSession, fake_redis: Any) -> None:
    rule = {
        "id": "r1", "name": "Hi", "enabled": True, "trigger": "first_message", "channel": "both",
        "keywords": "", "match_mode": "any", "auto_reply": "Welcome",
    }
    p, lead = await _chat(
        db_session, "email", "a@x.co", limits={"email_day": 2, "email_person_hour": 5},
        email_settings={"bot_enabled": True}, widget_settings={"chatbot_rules": [rule]},
    )
    with patch("app.services.email_inbox.send_email_reply", new=AsyncMock(return_value=None)) as send:
        lead.bot_paused_at = NOW  # a teammate is answering: the bot sends nothing
        await _ask(db_session, p, lead, 4)
        assert await bot_limits.emails_sent(p.id) == 0
        for i in range(4):  # new senders, one welcome each
            new = Lead(project_id=p.id, subscriber_id=f"email:n{i}@x.co", channel="email")
            db_session.add(new)
            await db_session.commit()
            await _say(db_session, p, new, "hello", NOW, trigger="first_message")
            await db_session.refresh(new)
            assert new.needs_human is (i >= 2)
    assert send.await_count == 2
    assert await bot_limits.emails_sent(p.id) == 2


async def test_an_instagram_rule_that_cannot_be_sent_needs_a_person(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    rule = {
        "id": "r1", "name": "Hi", "enabled": True, "trigger": "message_contains", "channel": "both",
        "keywords": "hours", "match_mode": "any", "auto_reply": "9 to 5",
    }
    p, lead = await _chat(
        db_session, "instagram", ig_token="t", ig_user_id="me", limits={"instagram_hour": 1},
        widget_settings={"chatbot_rules": [rule]},
    )
    assert await acquire_dm_rate_slot(p.id, 1)
    await _say(db_session, p, lead, "hours")
    await db_session.refresh(lead)
    assert lead.needs_human


async def test_whatsapp_says_it_once_and_spends_no_more_of_the_day(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(
        db_session, "whatsapp", limits={"whatsapp_person_hour": 2}, whatsapp_settings={"status": "linked"}
    )
    with patch("app.services.whatsapp.send_text", new=AsyncMock(return_value=None)) as send:
        assert await _ask(db_session, p, lead, 10) == 2
    assert send.await_count == 3


async def test_a_full_instagram_hour_leaves_the_chat_for_a_person(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(
        db_session, "instagram", ig_token="t", ig_user_id="me", limits={"instagram_hour": 1}
    )
    with patch("app.services.bot.respond.send_dm", new=AsyncMock(side_effect=["m1", "m2"])) as send:
        assert await _ask(db_session, p, lead, 2) == 2
    assert send.await_count == 1
    await db_session.refresh(lead)
    assert lead.needs_human


async def test_instagram_ticket_buttons_cannot_be_pressed_for_ever(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(
        db_session, "instagram", ig_token="t", ig_user_id="me", limits={"instagram_person_hour": 2}
    )

    def tap(i: int) -> dict[str, Any]:
        message = {"mid": f"tap{i}", "text": "Raise", "quick_reply": {"payload": "TKT:no_ticket"}}
        event = {
            "sender": {"id": lead.subscriber_id}, "recipient": {"id": "me"},
            "timestamp": NOW + i, "message": message,
        }
        return {"object": "instagram", "entry": [{"id": "me", "messaging": [event]}]}

    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(db_session.bind, expire_on_commit=False)
    with (
        patch("app.services.bot.respond.send_dm", new=AsyncMock(return_value=None)) as send,
        patch("app.workers.tasks.AsyncSessionLocal", maker),
        patch("app.workers.tasks._refresh_instagram_photo", new=AsyncMock()),
    ):
        for i in range(8):
            await tasks.process_webhook_payload({}, tap(i), NOW)
    assert send.await_count == 5  # twice the limit, and one line that a person answers


async def test_email_limits_are_the_projects_own(db_session: AsyncSession, fake_redis: Any) -> None:
    p, lead = await _chat(db_session, "email", "a@x.co", limits={"email_person_hour": 2, "email_day": 3})
    assert [await bot_limits.take_email(p, "A@x.co ") for _ in range(3)] == [True, True, False]
    assert await bot_limits.take_email(p, "email:a@x.co") is False  # the same person
    await bot_limits.reached(db_session, p, lead, NOW)
    assert (await bot_limits.state(p, lead) or {})["why"] == "person"
    assert await _notes(db_session, lead) == ["The bot stopped here: it reached its limit of 2 emails an hour"]
    assert await _bot(db_session) == []  # nothing is sent: two mailboxes could answer each other
    assert await bot_limits.take_email(p, "b@x.co") is True
    assert await bot_limits.take_email(p, "c@x.co") is False  # the mailbox had its three
    assert await bot_limits.emails_sent(p.id) == 3
    third = Lead(project_id=p.id, subscriber_id="email:c@x.co", channel="email")
    db_session.add(third)
    await db_session.commit()
    await bot_limits.reached(db_session, p, third, NOW)
    assert (await bot_limits.state(p, third) or {})["why"] == "mailbox"
    p.limits = {"email_person_hour": 2, "email_day": 10}
    assert await bot_limits.take_email(p, "c@x.co") is True  # refused ones were not counted


async def test_limits_page(api_client: AsyncClient, db_session: AsyncSession, fake_redis: Any) -> None:
    p, _ = await _chat(db_session)
    url = f"/api/projects/{p.id}/limits"
    assert (await api_client.get(url)).status_code == 401
    await _login(api_client, p.id)
    page = (await api_client.get(url)).json()
    assert page["limits"]["whatsapp_person_hour"] == {"value": 15, "default": 15, "min": 1, "max": 100}
    assert "web_person_hour" not in page["limits"]  # the website has no setting
    assert page["channels"]["email"] == {"reached": 0, "sent": 0}

    page = (await api_client.patch(url, json={"whatsapp_person_hour": 12, "email_day": 100})).json()
    assert page["limits"]["whatsapp_person_hour"]["value"] == 12
    page = (await api_client.patch(url, json={"email_day": 50})).json()
    assert (page["limits"]["whatsapp_person_hour"]["value"], page["limits"]["email_day"]["value"]) == (12, 50)
    await api_client.patch(url, json={"whatsapp_person_hour": 15})
    await db_session.refresh(p)
    assert p.limits == {"email_day": 50}  # the usual number isn't kept

    for bad in ({"whatsapp_person_hour": 0}, {"whatsapp_person_hour": 101}, {"email_day": -5},
                {"email_day": "9"}, {"email_day": 1.5}, {"email_day": True}, {"web_person_hour": 9}):
        assert (await api_client.patch(url, json=bad)).status_code == 422, bad
    await db_session.refresh(p)
    assert p.limits == {"email_day": 50}


async def test_only_admins_and_the_projects_manager_change_limits(
    api_client: AsyncClient, db_session: AsyncSession, fake_redis: Any
) -> None:
    from app.core.security import hash_password

    p, _ = await _chat(db_session)
    users = []
    for name in ("agent", "boss"):
        users.append(TeamUser(username=name, display_name=name, password_hash=hash_password("Secret-pass1")))
    db_session.add_all(users)
    await db_session.flush()
    db_session.add_all([
        ProjectMember(project_id=p.id, user_id=users[0].id),
        ProjectMember(project_id=p.id, user_id=users[1].id, scope="manager"),
    ])
    await db_session.commit()
    for name, allowed in (("agent", 403), ("boss", 200)):
        api_client.cookies.clear()
        await api_client.post("/api/auth/login", json={"username": name, "password": "Secret-pass1"})
        url = f"/api/projects/{p.id}/limits"
        assert (await api_client.get(url)).status_code == allowed
        assert (await api_client.patch(url, json={"email_day": 9})).status_code == allowed


async def test_a_teammate_lets_the_bot_go_on(
    api_client: AsyncClient, db_session: AsyncSession, fake_redis: Any
) -> None:
    p, lead = await _chat(db_session, limits={"web_person_hour": 1})
    db_session.add(Message(project_id=p.id, subscriber_id=lead.subscriber_id, role="lead", text="hi", created_at_ms=NOW))
    await _ask(db_session, p, lead, 2)
    await _login(api_client, p.id)
    chat = f"/api/inbox/threads/{lead.subscriber_id}"
    assert (await api_client.get(chat)).json()["lead"]["bot_limit"]["why"] == "person"
    assert (await api_client.post(f"{chat}/bot-limit/reset")).json() == {"status": "ok"}
    assert (await api_client.get(chat)).json()["lead"]["bot_limit"] is None
    assert await _ask(db_session, p, lead, 1) == 1


@pytest.mark.parametrize("limits", [None, {}, {"web_person_hour": "x"}, {"web_person_hour": True}])
def test_odd_saved_values_fall_back_to_the_usual(limits: Any) -> None:
    assert bot_limits.limit(Project(name="x", limits=limits), "web_person_hour") == 100
    assert bot_limits.limit(Project(name="x", limits={"email_day": 10**9}), "email_day") == 2000


async def test_storage_warning_rings_once_for_each_level(
    db_session: AsyncSession, fake_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, _ = await _chat(db_session)
    db_session.add_all([
        TeamUser(username="second", display_name="S", password_hash="x", is_admin=True),
        TeamUser(username="agent", display_name="A", password_hash="x"),
    ])
    await db_session.commit()
    now: dict[str, Any] = {}
    monkeypatch.setattr(storage_watch, "storage_usage", AsyncMock(side_effect=lambda: now or None))
    told = []
    for used in (None, 10, 20, 21, 24, 24.5, 21, 10, 20):
        now = {} if used is None else {"used": used, "limit": 25.0}
        told.append(await storage_watch.watch_storage(db_session))
    assert told == [None, None, 80, None, 95, None, None, None, 80]
    rows = (await db_session.scalars(select(Notification).order_by(Notification.id))).all()
    assert {r.username for r in rows} == {get_settings().ADMIN_USERNAME, "second"}
    assert len(rows) == 6 and rows[0].kind == "storage" and rows[0].project_id == p.id
    assert "80%" in rows[0].body


async def test_storage_warning_shows_in_every_projects_bell(
    api_client: AsyncClient, db_session: AsyncSession, fake_redis: Any
) -> None:
    p, _ = await _chat(db_session)
    p2, _ = await _chat(db_session)
    db_session.add(Notification(
        username=get_settings().ADMIN_USERNAME, project_id=p.id, kind="storage", subscriber_id="",
        title="File storage is almost full", body="", created_at_ms=NOW,
    ))
    await db_session.commit()
    await _login(api_client, p2.id)
    bell = (await api_client.get(f"/api/notifications?project_id={p2.id}")).json()
    assert bell["unread"] == 1 and bell["items"][0]["kind"] == "storage"
