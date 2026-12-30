"""Settings with strange values, several people saving at once, and years of messages."""

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import email_inbox
from app.services.chat_settings import (
    _CHECKS,
    CHAT_EDITOR_KEYS,
    clean_chat_settings,
    readable,
)
from app.services.tickets import clean_settings
from tests.test_flow_history import _login

SITE = "https://shop.example"
STRANGE: list[Any] = [
    None, "", "x" * 200_000, "<script>", -1, 1e300, float("inf"), True, [], [1, None], {}, {"a": 1},
]  # fmt: skip


@pytest.fixture
async def boss(api_client: AsyncClient, project: Project) -> AsyncClient:
    await _login(api_client, project)
    return api_client


async def _save(boss: AsyncClient, project: Project, **body: Any) -> dict[str, Any]:
    r = await boss.patch(f"/api/projects/{project.id}", json=body)
    assert r.status_code == 200, r.text
    return dict(r.json())


# --- strange values -------------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(_CHECKS))
def test_no_strange_value_is_ever_stored(key: str) -> None:
    for value in STRANGE:
        kept = clean_chat_settings({key: value})
        assert len(str(kept)) < 1500
        # Saving what was saved changes nothing.
        assert clean_chat_settings(kept) == kept


def test_real_values_are_kept_as_they_are() -> None:
    real = {
        "title": "Shop 👋", "color": "#0b5cff", "header_color": "", "side_offset": 24,
        "chat_wallpaper": "doodle-green", "heading_font": "", "help_tab": False,
        "starter_prompts": ["Price?"], "hide_on_paths": ["/checkout"], "privacy_url": "/privacy",
        "avatar_url": "https://cdn.example/a.png", "identify_mode": "login",
    }  # fmt: skip
    assert clean_chat_settings(real) == real
    assert clean_chat_settings({"glass": True, "updates": {}, "chatbot_rules": []}) == {}
    assert clean_chat_settings({"title": "A", "ask_contact": True}, CHAT_EDITOR_KEYS) == {"title": "A"}


async def test_a_bad_value_already_stored_never_stops_the_chatbot(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    for bad in ([1], {"a": 1}, 7, "x" * 200_000):
        project.widget_origins = [SITE]
        project.widget_settings = {**dict.fromkeys(CHAT_EDITOR_KEYS, bad), "updates": {"icon": bad}}
        await db_session.commit()
        r = await api_client.get(f"/api/widget/{project.widget_key}/config", headers={"Origin": SITE})
        assert r.status_code == 200 and len(r.content) < 10_000
    assert readable({"glass": 1, "theme": "dark", "title": []}) == {"glass": 1, "theme": "dark"}


async def test_strange_project_settings_are_refused_or_left_alone(
    boss: AsyncClient, project: Project
) -> None:
    before = (await boss.get(f"/api/projects/{project.id}")).json()
    empty = ("name", "bot_threshold", "ai_system_prompt", "handoff_message", "ai_chatbot")
    assert await _save(boss, project, **dict.fromkeys(empty)) == before
    for bad in (
        {"handoff_message": "x" * 4001}, {"ai_system_prompt": "x" * 20_001},
        {"widget_origins": ["https://[x"]}, {"widget_origins": ["https://me:pw@shop.com"]},
        {"widget_origins": ["https://*"]}, {"widget_origins": ["https://a.com:99999"]},
        {"widget_origins": [f"a{n}.com" for n in range(201)]},
        {"ticket_settings": {"hours_enabled": True, "days": []}}, {"ticket_settings": {"days": [True]}},
    ):  # fmt: skip
        r = await boss.patch(f"/api/projects/{project.id}", json=bad)
        assert r.status_code in (400, 422), bad
    sites = ["Shop.example/page", "https://a.com:443", "http://localhost:3000", "https://a.com"]
    saved = await _save(boss, project, widget_origins=sites)
    assert saved["widget_origins"] == [SITE, "https://a.com", "http://localhost:3000"]


async def test_updates_look_and_blank_saved_replies(boss: AsyncClient, project: Project) -> None:
    for bad in ([], {}, [1]):
        r = await boss.put("/api/updates/settings", json={"icon": bad, "layout": bad})
        assert r.status_code == 200 and r.json()["icon"] == "megaphone"
    q = f"/api/saved-replies?project_id={project.id}"
    assert (await boss.post(q, json={"title": "  ", "text": "Hi"})).status_code == 422
    r = await boss.post(q, json={"title": " Hi ", "text": " Hello "})
    assert (r.json()["title"], r.json()["text"]) == ("Hi", "Hello")


def test_working_days_are_only_needed_when_hours_are_on() -> None:
    assert clean_settings({"days": []})["days"] == []


# --- two people at once ---------------------------------------------------------------------------


async def test_each_person_changes_only_what_they_changed(boss: AsyncClient, project: Project) -> None:
    await _save(boss, project, widget_origins=["a.com", "b.com"], ticket_settings={"start": "09:00"})
    seen = ["https://a.com", "https://b.com"]
    # Asha adds a website; Ravi, whose page still shows two, removes one and adds his.
    await _save(boss, project, widget_origins=[*seen, "asha.com"], widget_origins_seen=seen)
    now = await _save(boss, project, widget_origins=["b.com", "ravi.com"], widget_origins_seen=seen)
    assert now["widget_origins"] == ["https://b.com", "https://ravi.com", "https://asha.com"]

    await _save(boss, project, widget_settings={"title": "Asha"}, ticket_settings={"auto_assign": True})
    now = await _save(
        boss, project, widget_settings={"greeting": "Ravi"}, ticket_settings={"reply_target_min": 30}
    )
    assert (now["widget_settings"]["title"], now["widget_settings"]["greeting"]) == ("Asha", "Ravi")
    hours = now["ticket_settings"]
    assert (hours["auto_assign"], hours["reply_target_min"], hours["start"]) == (True, 30, "09:00")


async def test_two_people_adding_a_custom_field(boss: AsyncClient) -> None:
    async def put(fields: list[dict[str, Any]], seen: list[dict[str, Any]]) -> list[dict[str, Any]]:
        r = await boss.put("/api/custom-fields", json={"fields": fields, "seen": seen})
        return list(r.json()["fields"])

    first = await put([{"label": "Order"}], [])
    await put([*first, {"label": "Asha"}], first)
    both = await put([*first, {"label": "Ravi"}], first)
    assert [f["label"] for f in both] == ["Order", "Ravi", "Asha"]
    # Someone still looking at the first list removes Order: the newer two stay.
    assert [f["label"] for f in await put([], first)] == ["Ravi", "Asha"]


async def test_two_people_changing_the_help_site(boss: AsyncClient) -> None:
    seen = {"title": "", "hero_title": "", "show_chat": True}
    for change in ({"title": "Asha"}, {"hero_title": "Ravi"}):
        body = {"settings": {**seen, **change}, "seen": seen}
        assert (await boss.put("/api/help/settings", json=body)).status_code == 200
    raw = (await boss.get("/api/help/settings")).json()["raw"]
    assert (raw["title"], raw["hero_title"]) == ("Asha", "Ravi")


# --- the mailbox is read while someone changes it ----------------------------------------------


def _mailbox(project: Project) -> None:
    project.email_address = "help@shop.example"
    project.email_settings = {
        "imap_host": "imap.shop.example", "username": "help@shop.example", "folder": "Help",
        "password_enc": "secret", "status": "connected", "last_uid": 5, "uidvalidity": 1,
        "signature": "Old",
    }  # fmt: skip


async def _read(db: AsyncSession, project: Project, meanwhile: dict[str, Any]) -> None:
    async def fetch(*_: object) -> SimpleNamespace:
        for key, value in meanwhile.items():
            setattr(project, key, value)
        await db.commit()
        return SimpleNamespace(uidvalidity=1, last_uid=9, raws=[])

    config = AsyncMock(side_effect=lambda _address, es, _db: (SimpleNamespace(), es))
    with (
        patch.object(email_inbox.microsoft_mail, "mailbox_config", config),
        patch.object(email_inbox.mail, "fetch_new", fetch),
    ):
        assert await email_inbox.check_mailbox(db, project) == 0


async def test_a_disconnected_mailbox_stays_disconnected(
    db_session: AsyncSession, project: Project
) -> None:
    _mailbox(project)
    await db_session.commit()
    await _read(db_session, project, {"email_address": None, "email_settings": {}})
    assert (project.email_address, project.email_settings) == (None, {})


async def test_a_new_signature_is_kept_while_emails_are_read(
    db_session: AsyncSession, project: Project
) -> None:
    _mailbox(project)
    await db_session.commit()
    await _read(db_session, project, {"email_settings": {**project.email_settings, "signature": "New"}})
    assert (project.email_settings["signature"], project.email_settings["last_uid"]) == ("New", 9)


# --- the graphs -----------------------------------------------------------------------------------


async def test_the_channel_graphs_count_right(
    boss: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    now = int(time.time() * 1000)
    hour = 3_600_000
    chats = {
        "answered": ("web", [("lead", 5), ("bot", 4), ("agent", 3)]),
        "waiting": ("web", [("bot", 6), ("lead", 2)]),  # what came before the question is no answer
        "only-bot": ("instagram", [("bot", 1), ("note", 1)]),
        "old": ("instagram", [("lead", 24 * 40)]),
    }
    for sid, (channel, said) in chats.items():
        db_session.add(Lead(project_id=project.id, subscriber_id=sid, channel=channel))
        await db_session.flush()
        db_session.add_all(
            Message(project_id=project.id, subscriber_id=sid, role=role, text="x",
                    created_at_ms=now - ago * hour)
            for role, ago in said
        )  # fmt: skip
    await db_session.commit()
    for span in ("24h", "7d", "30d"):
        d = (await boss.get(f"/api/projects/{project.id}/channel-stats?range={span}")).json()
        web, insta = d["channels"]["web"], d["channels"]["instagram"]
        assert (web["total_received"], web["total_replied"]) == (2, 3)
        assert (sum(web["received"]), sum(web["replied"])) == (2, 3)
        assert (web["chats"], web["chats_answered"]) == (2, 1)
        assert (insta["total_replied"], insta["chats"], insta["chats_answered"]) == (1, 0, 0)
    d = (await boss.get(f"/api/projects/{project.id}/instagram-stats")).json()
    assert (d["total_sent"], d["total_received"]) == (1, 0)
    assert sum(day["sent"] for day in d["daily"]) == 1
