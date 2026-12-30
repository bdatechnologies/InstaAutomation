"""The Help Center with several editors, odd input, many readers and a busy bot."""

import json
import re
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.help import HelpArticle, HelpSearch
from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services import help_center as hc
from app.services import help_import, help_search, help_site
from app.services.bot import embedder as embedder_mod
from app.workers import tasks
from tests.test_flow_together import worker_db  # noqa: F401 - fixture
from tests.test_help_center import _login, fake_embedder  # noqa: F401 - fixture

H = "/api/help"
WORDS = "<p>Refunds take five days to reach your bank.</p>"


@pytest.fixture
async def shop(api_client: AsyncClient, db_session: AsyncSession) -> Project:
    help_search._indexes.clear()
    help_site._lists.clear()
    p = Project(name="Acme", help_slug="acme")
    db_session.add(p)
    await db_session.commit()
    await _login(api_client, p)
    return p


async def _write(
    c: AsyncClient, title: str = "Refunds", body: str = WORDS, live: bool = True, **more: Any
) -> int:
    i = int((await c.post(f"{H}/articles", json={"title": title})).json()["id"])
    r = await c.patch(f"{H}/articles/{i}", json={"body_html": body, **more})
    assert r.status_code == 200, r.text
    if live:
        r = await c.post(f"{H}/articles/{i}/publish")
        assert r.status_code == 200, r.text
    return i


# --- several people -------------------------------------------------------------------------


async def test_an_older_screen_does_not_undo_a_teammates_text(
    api_client: AsyncClient, shop: Project
) -> None:
    i = await _write(api_client, live=False)
    rev = (await api_client.get(f"{H}/articles/{i}")).json()["rev"]
    url = f"{H}/articles/{i}"
    asha = await api_client.patch(url, json={"body_html": "<p>Asha</p>", "seen_rev": rev})
    assert asha.status_code == 200 and asha.json()["rev"] != rev
    late = await api_client.patch(url, json={"body_html": "<p>Ravi</p>", "seen_rev": rev})
    assert late.status_code == 409 and "Someone else" in late.json()["detail"]
    assert (await api_client.post(f"{url}/publish?seen_rev={rev}")).status_code == 409
    assert (await api_client.get(url)).json()["body_html"] == "<p>Asha</p>"
    # Moving it or changing who may see it is no change of the text.
    r = await api_client.patch(url, json={"audience": "team", "seen_rev": rev})
    assert r.status_code == 200 and r.json()["rev"] == asha.json()["rev"]


async def test_blank_names_are_refused(api_client: AsyncClient, shop: Project) -> None:
    assert (await api_client.post(f"{H}/collections", json={"title": "  "})).status_code == 422
    c = (await api_client.post(f"{H}/collections", json={"title": " Money "})).json()
    assert c["title"] == "Money"
    r = await api_client.post(f"{H}/sections", json={"title": " ", "collection_id": c["id"]})
    assert r.status_code == 422


async def test_deleting_a_collection_keeps_its_articles(
    api_client: AsyncClient, shop: Project
) -> None:
    c = (await api_client.post(f"{H}/collections", json={"title": "Money"})).json()["id"]
    s = await api_client.post(f"{H}/sections", json={"title": "Banks", "collection_id": c})
    body = {"title": "A", "collection_id": c, "section_id": s.json()["id"]}
    i = (await api_client.post(f"{H}/articles", json=body)).json()["id"]
    assert (await api_client.delete(f"{H}/collections/{c}")).status_code == 204
    a = (await api_client.get(f"{H}/articles/{i}")).json()
    assert (a["collection_id"], a["section_id"]) == (None, None)


# --- odd input ------------------------------------------------------------------------------


@pytest.mark.parametrize("ref", ["²", "³-x", "١", "99999999999999999999", "-1", "x"])
async def test_strange_addresses_are_not_found(
    api_client: AsyncClient, shop: Project, ref: str
) -> None:
    for kind in ("articles", "collections"):
        assert (await api_client.get(f"/help/acme/{kind}/{ref}")).status_code == 404


async def test_a_picture_or_video_alone_is_an_article(
    api_client: AsyncClient, shop: Project
) -> None:
    await _write(api_client, "Map", '<p><img src="https://x.co/map.png"></p>')
    await _write(api_client, "Film", '<iframe src="https://www.youtube.com/embed/a"></iframe>')
    i = await _write(api_client, "Refused", '<p><img src="http://x.co/a.png"></p>', live=False)
    assert (await api_client.post(f"{H}/articles/{i}/publish")).status_code == 400


async def test_a_title_cannot_break_out_of_the_hidden_data(
    api_client: AsyncClient, shop: Project
) -> None:
    title = "<!--<script>"
    i = await _write(api_client, title, description="</script><b>x")
    page = (await api_client.get(f"/help/acme/articles/{i}", follow_redirects=True)).text
    data = re.search(r'ld\+json">(.*?)</script>', page, re.S)
    assert data is not None and "<" not in data.group(1)
    assert json.loads(data.group(1))[0]["headline"] == title


async def test_footer_links_must_be_links(api_client: AsyncClient, shop: Project) -> None:
    r = await api_client.put(f"{H}/settings", json={"settings": {"footer_links": ["x"]}})
    assert r.status_code == 400


def test_broken_websites_can_be_imported() -> None:
    words = "Refunds take five days and our team answers every question about delivery. " * 4
    deep = "<div>" * 5000 + f"<h1>Deep</h1><p>{words}</p>"
    never_closed = "<h1>Open</h1>" + "<p><b><i>word " * 5000
    for page in (deep, never_closed):
        found = help_import.extract_article("https://a.co/x", f"<body>{page}")
        assert found is not None and len(found.body_html) > 100


async def test_two_imports_do_not_start_together(fake_redis: Any) -> None:
    assert await help_import.claim(1)
    assert not await help_import.claim(1)
    assert await help_import.claim(2)


# --- readers --------------------------------------------------------------------------------


async def test_search_follows_every_change(api_client: AsyncClient, shop: Project) -> None:
    async def found(q: str) -> list[str]:
        for index in help_search._indexes.values():
            index.rest_until = 0  # on a slow computer it still rests from the last change
        r = await api_client.get(f"/api/help-site/acme/search?q={q}")
        return [x["title"] for x in r.json()]

    i = await _write(api_client)
    other = await _write(api_client, "Delivery", "<p>Parcels need a week.</p>")
    assert await found("bank") == ["Refunds"]
    r = (await api_client.get("/api/help-site/acme/search?q=bank")).json()
    assert "bank" in r[0]["snippet"]
    await api_client.patch(f"{H}/articles/{i}", json={"body_html": "<p>Ask the cashier.</p>"})
    assert await found("cashier") == []  # not published yet
    await api_client.post(f"{H}/articles/{i}/publish")
    assert (await found("cashier"), await found("bank")) == (["Refunds"], [])
    await api_client.patch(f"{H}/articles/{other}", json={"audience": "signed_in"})
    assert await found("parcels") == []
    await api_client.patch(f"{H}/articles/{other}", json={"audience": "everyone"})
    assert await found("parcels") == ["Delivery"]
    await api_client.post(f"{H}/articles/{other}/unpublish")
    assert await found("parcels") == []


async def test_readers_share_one_list_until_something_changes(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    i = await _write(api_client)
    asked: list[str] = []
    event.listen(
        db_session.get_bind(), "before_cursor_execute", lambda *a: asked.append(a[2])
    )

    async def lists_read() -> int:
        asked.clear()
        for _ in range(5):
            assert "Refunds" in (await api_client.get("/help/acme")).text
        return sum("ORDER BY help_articles.position" in q for q in asked)

    assert (await lists_read(), await lists_read()) == (1, 0)
    await api_client.patch(f"{H}/articles/{i}", json={"body_html": "<p>Typing</p>"})
    assert await lists_read() == 0  # only the draft changed
    await api_client.patch(f"{H}/articles/{i}", json={"audience": "team"})
    assert "Refunds" not in (await api_client.get("/help/acme")).text


async def test_lists_do_not_read_the_texts(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    c = (await api_client.post(f"{H}/collections", json={"title": "Money"})).json()
    i = await _write(api_client, collection_id=c["id"], move=True)
    await _write(api_client, "Second", collection_id=c["id"], move=True)
    asked: list[str] = []
    event.listen(
        db_session.get_bind(), "before_cursor_execute", lambda *a: asked.append(a[2])
    )
    pages = ["/help/acme", f"/help/acme/collections/{c['id']}-money", "/help/acme/sitemap.xml"]
    for url in [*pages, H, f"{H}/stats"]:
        assert (await api_client.get(url)).status_code == 200
    chosen = [q.split("FROM")[0] for q in asked if "FROM help_articles" in q]
    assert chosen and not any("body_html," in q.replace("\n", "") + "," for q in chosen
                              if "!=" not in q)  # fmt: skip
    page = await api_client.get(f"/help/acme/articles/{i}-refunds")
    assert "Second" in page.text  # related articles are still there
    rows = (await api_client.get(H)).json()["articles"]
    assert [r["has_unpublished_changes"] for r in rows] == [False, False]
    await api_client.patch(f"{H}/articles/{i}", json={"title": "New"})
    rows = (await api_client.get(H)).json()["articles"]
    assert [r["has_unpublished_changes"] for r in rows] == [True, False]


async def test_a_nasty_search_is_cheap() -> None:
    index = help_search.SearchIndex()
    a = HelpArticle(id=1, project_id=1, position=1, published_title="A", published_at_ms=1)
    index.add(a, "<p>" + " ".join(f"zq{n:x}word" for n in range(5000)) + "</p>")
    with patch.object(help_search.difflib, "get_close_matches", return_value=[]) as compared:
        help_search.find(index.snapshot(), [a], " ".join(f"wrong{chr(97 + n)}" for n in range(26)))
    assert compared.call_count <= help_search.MAX_TERMS


async def test_the_search_page_has_a_limit_too(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    await _write(api_client)
    for _ in range(61):
        r = await api_client.get("/help/acme/search?q=refunds")
    assert r.status_code == 200 and "a lot of searches" in r.text
    logged = await db_session.scalar(select(func.count()).select_from(HelpSearch))
    assert (logged or 0) <= 10


# --- the bot's copy -------------------------------------------------------------------------


async def _docs(db: AsyncSession) -> list[KnowledgeDoc]:
    return list((await db.scalars(select(KnowledgeDoc))).all())


class _During:
    """Does something while the article is being learned."""

    def __init__(self, what: Any) -> None:
        self.what = what

    def embed(self, texts: list[str], kind: str) -> np.ndarray:
        self.what()
        return np.ones((len(texts), 4), dtype=np.float32)


async def test_taken_offline_while_the_bot_learns_it(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    i = await _write(api_client)
    article = await db_session.get(HelpArticle, i)
    assert article is not None
    real = hc._reread

    async def offline(db: AsyncSession, article_id: int) -> HelpArticle | None:
        article.published_body_html = article.published_at_ms = None
        await db.flush()
        return await real(db, article_id)

    with patch.object(hc, "_reread", offline):
        assert not await hc.sync_article_to_bot(db_session, i)
    assert await _docs(db_session) == []


async def test_the_worker_learns_all_that_is_waiting_once(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project, worker_db: None  # noqa: F811
) -> None:
    ids = [await _write(api_client, f"Article {n}") for n in range(5)]
    await _write(api_client, "Draft", live=False)
    assert await hc.articles_to_learn(db_session) == ids[::-1]  # newest first
    await tasks.learn_help_articles_job({})
    assert await hc.articles_to_learn(db_session) == []
    assert len(await _docs(db_session)) == 5
    # Published again: the same copy is brought up to date.
    await api_client.patch(f"{H}/articles/{ids[0]}", json={"body_html": "<p>Ten days.</p>"})
    await api_client.post(f"{H}/articles/{ids[0]}/publish")
    await tasks.learn_help_articles_job({})
    texts = (await db_session.scalars(select(KnowledgeItem.text))).all()
    assert len(await _docs(db_session)) == 5 and sum("Ten days" in t for t in texts) == 1


async def test_one_bad_article_does_not_stop_the_others(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project, worker_db: None  # noqa: F811
) -> None:
    bad, good = await _write(api_client, "Bad"), await _write(api_client, "Good")
    real = hc.sync_article_to_bot

    async def learn(db: AsyncSession, article_id: int) -> bool:
        if article_id == bad:
            raise RuntimeError("boom")
        return await real(db, article_id)

    with patch.object(tasks, "sync_article_to_bot", learn):
        await tasks.learn_help_articles_job({})
    assert await hc.articles_to_learn(db_session) == [bad] and good != bad
    assert not tasks._learning["now"]


async def test_a_new_address_moves_the_bots_links(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    i = await _write(api_client)
    await hc.sync_article_to_bot(db_session, i)
    before = shop.knowledge_version
    await api_client.put(f"{H}/settings", json={"settings": {}, "slug": "new-name"})
    await db_session.refresh(shop)
    (doc,) = await _docs(db_session)
    assert "/help/new-name/articles/" in (doc.source_url or "")
    assert shop.knowledge_version > before


async def test_insights_count_everything(
    api_client: AsyncClient, db_session: AsyncSession, shop: Project
) -> None:
    now = hc.now_ms()
    for n, (q, found) in enumerate([("Refund", 0), ("refund", 2), ("gift", 0), ("old", 0)]):
        at = now if q != "old" else now - 40 * 86_400_000
        db_session.add(HelpSearch(project_id=shop.id, query=q, query_key=q.lower(),
                                  results=found, created_at_ms=at + n))  # fmt: skip
        await db_session.flush()
    await db_session.commit()
    s = (await api_client.get(f"{H}/stats?days=30")).json()
    assert (s["searches"], s["no_result_searches"]) == (3, 2)
    assert s["top_searches"][0] == {"query": "refund", "count": 2, "results": 2}
    assert [m["query"] for m in s["missing"]] == ["gift"]  # refund is answered by now


def test_the_worker_waits_for_a_slow_redis() -> None:
    from app.workers.arq_settings import get_redis_settings

    assert get_redis_settings().conn_timeout >= 10
    assert embedder_mod is not None
