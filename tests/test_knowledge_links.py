"""Links on the Knowledge page: slow sites, files, old pages and sites that go away."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.services.bot import crawler, ingest
from tests.test_bot import admin, arq_pool, fake_embedder  # noqa: F401 - fixtures

URLS = "/api/knowledge/urls"
WORDS = "Our office in Kolkata is open from nine to six, every day but Sunday and Diwali."


def _site(body: bytes, kind: str = "text/html") -> AsyncMock:
    return AsyncMock(return_value=("https://shop.example/help", kind, body))


@pytest.mark.parametrize(
    ("typed", "read_as"),
    [
        ("shop.example/help", "https://shop.example/help"),
        ("www.shop.co.in", "https://www.shop.co.in"),
        ("http://shop.example", "http://shop.example"),
    ],
)
def test_a_link_typed_without_https(typed: str, read_as: str) -> None:
    assert crawler.validate_public_url(typed) == read_as


@pytest.mark.parametrize(
    "bad", ["javascript:alert(1)", "file:///etc/passwd", "http://[bad/", "http://a.com:99999/",
            "localhost:8000", "127.0.0.1/x", "db.internal/x"],
)
def test_a_link_that_is_no_website(bad: str) -> None:
    with pytest.raises(ValueError):
        crawler.validate_public_url(bad)


async def test_a_site_that_never_ends_lets_go() -> None:
    async def drip(_url: str) -> tuple[str, str, bytes]:
        await asyncio.sleep(9)
        raise AssertionError

    with patch.object(crawler, "_get", drip), patch.object(crawler, "FETCH_SECONDS", 0.05):
        with pytest.raises(ingest.IngestError, match="too long to answer"):
            await crawler.fetch_page("https://shop.example")


async def test_a_file_is_not_read_as_a_page() -> None:
    for kind in ("application/pdf", "image/png", "application/octet-stream"):
        with patch.object(crawler, "_fetch", _site(b"%PDF-1.4 " + b"stuff " * 50, kind)):
            with pytest.raises(ingest.IngestError, match="upload it here"):
                await crawler.fetch_page("https://shop.example/price.pdf")


async def test_an_old_page_keeps_its_accents() -> None:
    page = f"<html><body><p>Le café coûte 5 £ à Orléans. {WORDS}</p></body></html>".encode("cp1252")
    named = page.replace(b"<html>", b"<html><head><meta charset='windows-1252'></head>")
    for kind, body in (("text/html; charset=windows-1252", page), ("text/html", named)):
        assert "café coûte 5 £ à Orléans" in crawler.extract_url_text(kind, body)
    hindi = f"<html><body>दिल्ली ऑफिस {WORDS}</body></html>".encode()
    assert "दिल्ली ऑफिस" in crawler.extract_url_text("text/html", hindi)


def test_a_title_is_not_said_twice() -> None:
    page = "<html><head><title>{}</title></head><body><h1>Refunds</h1><p>Within 7 days.</p></body>"
    twice = crawler.extract_url_text("text/html", page.format("Refunds | Shop").encode())
    assert twice.split("\n\n") == ["Refunds", "Within 7 days."]
    other = crawler.extract_url_text("text/html", page.format("Money back").encode())
    assert other.startswith("Money back")


async def test_a_site_that_is_down_keeps_what_the_bot_knows(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
    fake_embedder: object,  # noqa: F811
) -> None:
    added = await admin.post(URLS, json={"url": "shop.example/help", "whole_site": False})
    doc_id = added.json()["id"]
    with patch.object(crawler, "_fetch", _site(WORDS.encode(), "text/plain")):
        assert await crawler.sync_url_doc(db_session, doc_id)
    down = AsyncMock(side_effect=ingest.IngestError("The website answered with an error."))
    with patch.object(crawler, "_fetch", down):
        await crawler.sync_url_doc(db_session, doc_id)
    doc = await ingest.still_there(db_session, doc_id)
    assert doc is not None and doc.status == "ready" and doc.chunk_count == 1
    assert "still uses the older version" in (doc.error or "")


async def test_a_link_deleted_while_it_is_read_leaves_nothing(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
    fake_embedder: object,  # noqa: F811
) -> None:
    added = await admin.post(URLS, json={"url": "shop.example/help", "whole_site": True})
    doc_id = added.json()["id"]

    async def deleted_meanwhile(_url: str) -> tuple[str, str, bytes]:
        await admin.delete(f"/api/knowledge/docs/{doc_id}")
        return "https://shop.example/help", "text/plain", WORDS.encode()

    with patch.object(crawler, "_fetch", deleted_meanwhile):
        await crawler.sync_source(db_session, doc_id)
    for table in (KnowledgeDoc, KnowledgeItem):
        assert await db_session.scalar(select(func.count()).select_from(table)) == 0
