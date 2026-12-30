"""Updates and banners: several admins at once, thousands of visitors, and long lists."""

from typing import Any
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.banner import BannerSignup
from app.models.project import Project
from app.models.update import ProjectUpdate, UpdateReaction
from app.services import updates as svc
from tests.test_banners import SITE, _setup

HDR = {"Origin": SITE}
SHOP = "/api/widget/shop-key"


@pytest.fixture
async def shop(api_client: AsyncClient, db_session: AsyncSession) -> Project:
    project = await _setup(api_client, db_session)
    on = await api_client.put("/api/updates/settings", json={"enabled": True})
    assert on.status_code == 200
    return project


async def _banner(client: AsyncClient, name: str = "Sale", **design: Any) -> int:
    body = {"name": name, "enabled": True, "design": {"text": "Hi", **design}}
    made = await client.post("/api/banners", json=body)
    assert made.status_code == 201
    return int(made.json()["id"])


# --- banners -------------------------------------------------------------------------------------


async def test_emails_download_whatever_the_banner_is_called(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    ids = [await _banner(api_client, n, action="email") for n in ("दिवाली", "Diwali sale!")]
    db_session.add_all(
        BannerSignup(project_id=shop.id, banner_id=ids[0], email=f"p{i}@x.com", created_at_ms=i)
        for i in range(7)
    )
    await db_session.commit()
    with patch("app.api.routes.banners.CSV_PART", 3):  # read in several parts
        r = await api_client.get(f"/api/banners/{ids[0]}/signups.csv")
    assert r.status_code == 200 and 'filename="banner-emails.csv"' in r.headers[
        "content-disposition"
    ]
    lines = r.text.split("\r\n")[1:-1]
    assert [line.split(",")[0] for line in lines] == [f"p{i}@x.com" for i in range(7)]
    named = await api_client.get(f"/api/banners/{ids[1]}/signups.csv")
    assert 'filename="diwali-sale-emails.csv"' in named.headers["content-disposition"]


async def test_one_email_is_saved_once_even_at_the_same_moment(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    bid = await _banner(api_client, action="email")
    db_session.add(
        BannerSignup(project_id=shop.id, banner_id=bid, email="a@x.com", created_at_ms=1)
    )
    await db_session.commit()
    # The other request saved it between this one's look and its save.
    real = AsyncSession.scalar

    async def not_seen(self: AsyncSession, stmt: Any, *a: Any, **kw: Any) -> Any:
        return None if "banner_signups" in str(stmt) else await real(self, stmt, *a, **kw)

    with patch.object(AsyncSession, "scalar", not_seen):
        r = await api_client.post(
            f"{SHOP}/banner-email", json={"banner_id": bid, "email": "A@x.com"}, headers=HDR
        )
    assert r.status_code == 200
    assert await db_session.scalar(select(func.count()).select_from(BannerSignup)) == 1


async def test_changes_wait_their_turn(api_client: AsyncClient, shop: Project) -> None:
    ids = [await _banner(api_client, n) for n in ("a", "b")]
    with patch("app.api.routes.banners.lock_project", AsyncMock()) as lock:
        assert (await api_client.put("/api/banners/order", json={"ids": ids[::-1]})).is_success
    assert lock.await_count == 1
    assert [b["id"] for b in (await api_client.get("/api/banners")).json()] == ids[::-1]
    with patch("app.api.routes.updates.lock_project", AsyncMock()) as lock:
        assert (await api_client.post("/api/updates", json={"title": "T"})).status_code == 201
    assert lock.await_count == 1


async def test_impossible_numbers_are_refused_not_a_crash(
    api_client: AsyncClient, shop: Project
) -> None:
    bid = await _banner(api_client)
    json_type = {"Content-Type": "application/json"}
    for sent in ('{"name": NaN}', '{"starts_at_ms": Infinity}'):
        r = await api_client.patch(f"/api/banners/{bid}", content=sent, headers=json_type)
        assert r.status_code == 422 and r.json()["detail"][0]["msg"]
    sent = '{"design": {"text": "Hi", "delay_seconds": Infinity}}'
    r = await api_client.patch(f"/api/banners/{bid}", content=sent, headers=json_type)
    assert r.status_code == 200 and r.json()["design"]["delay_seconds"] == 0


# --- updates -------------------------------------------------------------------------------------


async def test_a_list_reads_only_the_start_of_long_stories(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    story = "<p>Opening words.</p>" + "<p>and much more</p>" * 2000
    made = await api_client.post(
        "/api/updates", json={"title": "Long", "body_html": story, "published": True}
    )
    pid = made.json()["id"]
    db_session.expunge_all()
    [(post, start)] = (await svc.feed(db_session, shop.id, 9_000_000_000_000))[0]
    assert "body_html" not in post.__dict__ and len(start) == svc.OPENING
    listed = (await api_client.get("/api/updates")).json()["updates"][0]
    shown = (await api_client.get(f"{SHOP}/updates", headers=HDR)).json()["updates"][0]
    whole = (await api_client.get(f"{SHOP}/updates/{pid}", headers=HDR)).json()
    assert listed["shown_summary"] == shown["summary"] == whole["summary"]
    assert shown["summary"].startswith("Opening words. and much more")
    assert len(whole["body_html"]) == len(story)


async def test_reactions_are_counted_once_in_a_while_but_yours_shows_at_once(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project,
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    post = ProjectUpdate(
        project_id=shop.id, title="T", published=True, published_at_ms=1, created_at_ms=1,
        updated_at_ms=1,
    )
    db_session.add(post)
    await db_session.commit()
    pid = post.id

    async def seen() -> dict[str, int]:
        r = await api_client.get(f"{SHOP}/updates", headers=HDR)
        return dict(r.json()["updates"][0]["reactions"])

    assert await seen() == {}
    db_session.add(UpdateReaction(update_id=pid, visitor="somebody", emoji="👍", created_at_ms=1))
    await db_session.commit()
    assert await seen() == {}  # remembered
    body = {"visitor": "visitor-one", "emoji": "👍"}
    mine = await api_client.post(f"{SHOP}/updates/{pid}/react", json=body, headers=HDR)
    assert mine.json()["reactions"] == {"👍": 2}
    assert await seen() == {"👍": 2}
    assert (await api_client.get("/api/updates")).json()["updates"][0]["reactions"] == {"👍": 2}
