"""Setting up a project: working hours by the clock on the wall, two admins on one banner or team,
and help links that lead nowhere."""

from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.knowledge import KnowledgeDoc
from app.models.project import Project
from app.services import tickets as svc
from app.services.bot.citations import cite
from app.services.bot.engine import BotReply
from app.services.bot.knowledge import Entry, Match
from tests.test_help_center import _login, fake_embedder  # noqa: F401

HOUR = 3_600_000


def _ms(*when: int) -> int:
    return int(datetime(*when, tzinfo=UTC).timestamp() * 1000)  # type: ignore[arg-type, misc]


def _shop(zone: int) -> Project:
    hours = {"hours_enabled": True, "days": [0, 1, 2, 3, 4, 5, 6], "start": "09:00", "end": "17:00"}
    return Project(name="Shop", ticket_settings={**hours, "tz_offset_minutes": zone})


@pytest.mark.parametrize(
    ("zone", "day", "opens"),  # 9:00 on the clock there, in UTC
    [
        (60, (2027, 1, 4), 9),  # UK, winter
        (60, (2027, 3, 27), 9),  # the day before the clocks change
        (60, (2027, 3, 28), 8),  # the day they do
        (60, (2027, 10, 30), 8),
        (60, (2027, 10, 31), 9),
        (-300, (2027, 1, 4), 14),  # New York
        (-300, (2027, 3, 13), 14),
        (-300, (2027, 3, 14), 13),
        (-300, (2027, 11, 6), 13),
        (-300, (2027, 11, 7), 14),
        (-480, (2027, 7, 1), 16),  # Los Angeles
        (-480, (2027, 12, 1), 17),
        (0, (2027, 7, 1), 9),  # UTC never moves
        (240, (2027, 7, 1), 5),  # nor does Dubai
    ],
)
def test_working_hours_follow_the_clock_there(zone: int, day: tuple[int, int, int], opens: int) -> None:
    shop = _shop(zone)
    start = _ms(*day, opens)
    assert not svc.within_working_hours(shop, start - 1)
    assert svc.within_working_hours(shop, start)
    assert svc.within_working_hours(shop, start + 8 * HOUR - 1)
    assert not svc.within_working_hours(shop, start + 8 * HOUR)
    # What visitors read agrees: "back at 9:00" while closed, and the time written in a text.
    assert svc.next_open_ms(shop, start - 5 * HOUR) == start
    assert svc.local_time(shop, start).endswith("9:00 AM")
    assert svc.working_ms_between(shop, start - 2 * HOUR, start + 10 * HOUR) == 8 * HOUR


def test_india_is_as_before() -> None:
    shop = _shop(330)
    for month in (1, 7):
        assert svc.next_open_ms(shop, _ms(2027, month, 5, 1)) == _ms(2027, month, 5, 3, 30)


def test_back_at_is_right_over_the_change_of_the_clocks() -> None:
    # Closed since Saturday 17:00; the clocks go forward that night.
    assert svc.next_open_ms(_shop(60), _ms(2027, 3, 27, 18)) == _ms(2027, 3, 28, 8)


async def test_two_admins_change_one_banner(api_client: AsyncClient, project: Project) -> None:
    await _login(api_client, project)
    made = await api_client.post(
        "/api/banners", json={"name": "Sale", "design": {"text": "Old", "button_label": "Buy"}}
    )
    url, design = f"/api/banners/{made.json()['id']}", made.json()["design"]
    await api_client.patch(url, json={"design": {"button_label": "Shop now"}})
    got = (await api_client.patch(url, json={"design": {"text": "New"}})).json()["design"]
    assert (got["text"], got["button_label"]) == ("New", "Shop now")
    # A whole design still counts as a whole, and a mistake is still refused.
    got = (await api_client.patch(url, json={"design": design})).json()["design"]
    assert got == design
    assert (await api_client.patch(url, json={"design": {"text": " "}})).status_code == 400


async def test_two_admins_change_one_team(api_client: AsyncClient, project: Project) -> None:
    await _login(api_client, project)
    for name in ("asha", "bina", "chen"):
        r = await api_client.post(
            "/api/team",
            json={"username": name, "display_name": name, "password": "x" * 12, "project_ids": [project.id]},
        )
        assert r.status_code == 201, r.text
    made = await api_client.post("/api/inbox/teams", json={"name": "Billing", "members": ["asha"]})
    url = f"/api/inbox/teams/{made.json()['id']}"

    async def save(members: list[str], seen: list[str] | None = None) -> Any:
        body = {"members": members} | ({} if seen is None else {"members_seen": seen})
        return sorted((await api_client.patch(url, json=body)).json()["members"])

    assert await save(["asha", "bina"], ["asha"]) == ["asha", "bina"]
    # Opened before Bina was added: takes Asha out, puts Chen in, and Bina stays.
    assert await save(["chen"], ["asha"]) == ["bina", "chen"]
    # Bina was taken out meanwhile: a screen that still shows her doesn't bring her back.
    assert await save(["chen"]) == ["chen"]
    assert await save(["bina", "chen", "asha"], ["bina", "chen"]) == ["asha", "chen"]


async def _article(api_client: AsyncClient, title: str, audience: str) -> int:
    made = (await api_client.post("/api/help/articles", json={"title": title})).json()
    url = f"/api/help/articles/{made['id']}"
    await api_client.patch(url, json={"body_html": "<p>Some words here</p>", "audience": audience})
    assert (await api_client.post(f"{url}/publish")).status_code == 200
    return int(made["id"])


async def test_help_addresses_that_lead_nowhere(api_client: AsyncClient, project: Project) -> None:
    await _login(api_client, project)
    await _article(api_client, "Refunds", "everyone")
    settings = (await api_client.get("/api/help/settings")).json()
    home = f"/help/{settings['slug']}"
    for path in ("/articles/99999-gone", "/articles/words", "/collections/99999-gone"):
        r = await api_client.get(home + path)
        assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
        assert "We couldn't find that page" in r.text and f'href="{home}"' in r.text
        assert "noindex" in r.text and r.headers["cache-control"] == "no-store"
    # A question longer than the box allows is cut, not refused.
    assert (await api_client.get(f"{home}/search", params={"q": "refunds " * 60})).status_code == 200

    await api_client.put("/api/help/settings", json={"settings": {**settings["raw"], "enabled": False}})
    for path in ("", "/articles/1-refunds", "/collections/1-x", "/search?q=a"):
        r = await api_client.get(home + path)
        assert r.status_code == 404 and "This page isn't available" in r.text
        assert project.name not in r.text
    # What programs read stays as it was.
    api = await api_client.get(f"/api/help-site/{settings['slug']}/search?q=a")
    assert api.status_code == 404 and api.json()["detail"]


async def test_a_signed_in_article_gives_nothing_away(api_client: AsyncClient, project: Project) -> None:
    await _login(api_client, project)
    secret = await _article(api_client, "Secret VIP discount", "signed_in")
    home = f"/help/{(await api_client.get('/api/help/settings')).json()['slug']}"
    for ref in (f"{secret}", f"{secret}-guess", f"{secret}-secret-vip-discount"):
        r = await api_client.get(f"{home}/articles/{ref}", follow_redirects=False)
        assert r.status_code == 403 and "location" not in r.headers
        assert "vip" not in r.text.lower()
    for path in ("", "/sitemap.xml", "/search?q=secret"):
        assert "vip" not in (await api_client.get(home + path)).text.lower()


async def test_answers_do_not_link_to_a_help_site_that_is_off(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _login(api_client, project)
    slug = (await api_client.get("/api/help/settings")).json()["slug"]
    base = get_settings().BASE_URL.rstrip("/")
    help_page = KnowledgeDoc(
        project_id=project.id, filename="Refunds", source_url=f"{base}/help/{slug}/articles/1-refunds",
        created_at_ms=1,
    )
    website = KnowledgeDoc(
        project_id=project.id, filename="Prices", source_url="https://shop.com/prices", created_at_ms=1
    )
    db_session.add_all([help_page, website])
    await db_session.commit()
    used = [Match(Entry(d.id, "chunk", None, "text", doc_id=d.id), 0.9) for d in (help_page, website)]
    ai = BotReply("answer", "Money back [1]. It is $5 [2].", 0.9, "ai", used, used)
    own_words = BotReply("answer", "Money back.", 0.9, "qa", used[:1], used[:1])
    assert [s["label"] for s in (await cite(db_session, ai))[1]] == ["Refunds", "Prices"]
    assert len((await cite(db_session, own_words))[1]) == 1

    await db_session.refresh(project)
    project.help_settings = {**(project.help_settings or {}), "enabled": False}
    await db_session.commit()
    text, sources = await cite(db_session, ai)
    assert text == "Money back. It is $5. [1]"
    assert [(s["n"], s["label"]) for s in sources] == [(1, "Prices")]
    assert await cite(db_session, own_words) == ("Money back.", [])
