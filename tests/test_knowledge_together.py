"""The Knowledge page with many people and heavy files: nobody's work is lost, nothing stays on
"Syncing", and customers keep getting answers while files are read."""

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.services.bot import ingest
from app.services.bot.embedder import BATCH, BATCH_TOKENS, batches
from app.services.bot.file_text import extract_text
from app.services.bot.guidance import MAX_RULES, merge_rules
from app.workers import tasks
from tests.test_bot import admin, arq_pool, fake_embedder  # noqa: F401 - fixtures

DOCS = "/api/knowledge/docs"
QA = "/api/knowledge/qa"
RULES = "/api/knowledge/guidance"


@pytest.fixture
def worker_db(db_session: AsyncSession) -> AsyncGenerator[None, None]:
    @asynccontextmanager
    async def session() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    with patch.object(tasks, "AsyncSessionLocal", session):
        yield


async def _upload(admin: AsyncClient, name: str, text: str) -> int:  # noqa: F811
    r = await admin.post(DOCS, files={"file": (name, text.encode())})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _doc(db: AsyncSession, doc_id: int) -> KnowledgeDoc:
    doc = await ingest.still_there(db, doc_id)
    assert doc is not None
    return doc


async def _known(db: AsyncSession, doc_id: int) -> str:
    rows = await db.scalars(select(KnowledgeItem.text).where(KnowledgeItem.doc_id == doc_id))
    return " ".join(t or "" for t in rows)


# --- heavy files --------------------------------------------------------------------------------


def test_long_texts_are_learned_a_few_at_a_time() -> None:
    assert batches([]) == []
    assert batches([9] * (BATCH + 1)) == [(0, BATCH), (BATCH, BATCH + 1)]
    assert batches([512] * 6) == [(0, 4), (4, 6)]
    lengths = [int(n) for n in np.random.default_rng(1).integers(3, 512, 300)]
    runs = batches(lengths)
    assert [i for a, b in runs for i in range(a, b)] == list(range(300))
    assert all(max(lengths[a:b]) * (b - a) <= BATCH_TOKENS for a, b in runs)


def test_one_huge_paragraph_is_cut_quickly() -> None:
    text = " ".join(f"w{i}" for i in range(600_000))
    began = time.perf_counter()
    chunks = ingest.chunk_text(text)
    assert time.perf_counter() - began < 5  # took 10 s and more, and grew with the square
    assert chunks[0].split()[0] == "w0" and chunks[-1].split()[-1] == "w599999"
    assert chunks[1].split()[: ingest.OVERLAP_WORDS] == chunks[0].split()[-ingest.OVERLAP_WORDS :]


def test_text_without_spaces_is_cut_too() -> None:
    chunks = ingest.chunk_text("配送は無料です。" * 1_000)
    assert len(chunks) == 8 and "".join(chunks) == "配送は無料です。" * 1_000
    assert ingest.chunk_text("Free delivery. " * 300)[0].count("Free") > 100  # normal text isn't


def test_a_very_long_cell_is_no_damaged_file() -> None:
    about = "delivery " * 20_000
    assert "Gold" in extract_text("plans.csv", f"name,about\nGold,{about}".encode())


async def test_only_a_few_files_are_read_at_once(
    worker_db: None, fake_redis: object
) -> None:
    ctx = {"redis": AsyncMock()}
    with patch.object(tasks, "_reading_files", {"a", "b"}):
        await tasks.ingest_document_job(ctx, 7, "new.txt")
    ctx["redis"].enqueue_job.assert_awaited_once_with(
        "ingest_document_job", 7, "new.txt", _defer_by=2
    )


async def test_a_file_that_takes_too_long_says_so(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
    worker_db: None,
) -> None:
    doc_id = await _upload(admin, "slow.txt", "Open at nine.")

    async def slow(*_: object) -> None:
        await asyncio.sleep(5)

    with patch.object(tasks, "ingest_document", slow), patch.object(tasks, "FILE_SECONDS", 0.05):
        await tasks.ingest_document_job({}, doc_id)
    doc = await _doc(db_session, doc_id)
    assert doc.status == "failed" and "took too long" in (doc.error or "")
    assert not tasks._reading_files and not await get_redis().zcard(tasks.READING_KEY)


async def test_a_file_the_server_died_on_does_not_sync_forever(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
    worker_db: None,
) -> None:
    dead = await _upload(admin, "dead.txt", "Open at nine.")
    alive = await _upload(admin, "alive.txt", "Closed on Diwali.")
    now = time.time()
    await get_redis().zadd(
        tasks.READING_KEY, {f"file:{dead}:x": now - 1, f"file:{alive}:y": now + 50}
    )
    await tasks.look_after_knowledge({})
    doc = await _doc(db_session, dead)
    assert doc.status == "failed" and "restarted" in (doc.error or "")
    assert (await _doc(db_session, alive)).status == "processing"
    assert await get_redis().zcard(tasks.READING_KEY) == 1


# --- several people at once ---------------------------------------------------------------------


async def test_a_newer_file_wins_over_the_one_being_read(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
    fake_embedder: object,  # noqa: F811
) -> None:
    doc_id = await _upload(admin, "colour.txt", "The colour is red.")
    real = ingest.lock_knowledge

    async def newer_file_first(db: AsyncSession, project: object) -> None:
        doc = await _doc(db, doc_id)
        doc.content = b"The colour is purple."
        await db.commit()
        await real(db, project)  # type: ignore[arg-type]

    with patch.object(ingest, "lock_knowledge", newer_file_first):
        await ingest.ingest_document(db_session, doc_id)
    doc = await _doc(db_session, doc_id)
    assert doc.status == "processing" and doc.content == b"The colour is purple."
    await ingest.ingest_document(db_session, doc_id)
    assert await _known(db_session, doc_id) == "The colour is purple."


async def test_an_older_screen_does_not_undo_a_teammates_answer(
    admin: AsyncClient,  # noqa: F811
    arq_pool: AsyncMock,  # noqa: F811
) -> None:
    qa = (await admin.post(QA, json={"question": "Open on Sunday?", "answer": "No."})).json()
    body = {"question": "Open on Sunday?", "seen_ms": qa["updated_at_ms"]}
    first = await admin.patch(f"{QA}/{qa['id']}", json={**body, "answer": "Yes, from ten."})
    assert first.status_code == 200 and first.json()["updated_at_ms"] > qa["updated_at_ms"]
    late = await admin.patch(f"{QA}/{qa['id']}", json={**body, "answer": "No!"})
    assert late.status_code == 409 and "Yes, from ten" in late.json()["detail"]
    assert (await admin.get(QA)).json()[0]["answer"] == "Yes, from ten."


async def test_two_people_changing_the_rules_both_keep_theirs(
    admin: AsyncClient,  # noqa: F811
) -> None:
    async def put(rules: list[dict], before: list[dict]) -> list[dict]:
        r = await admin.put(RULES, json={"rules": rules, "before": before})
        assert r.status_code == 200, r.text
        return list(r.json()["rules"])

    page = await put([{"text": "Be kind."}, {"text": "Be brief."}], [])
    await put([*page, {"text": "Asha's rule."}], page)
    after = await put([{**page[0], "enabled": False}, {"text": "Ravi's rule."}], page)
    assert [(r["text"], r["enabled"]) for r in after] == [
        ("Be kind.", False), ("Asha's rule.", True), ("Ravi's rule.", True),
    ]
    many = [{"text": f"Rule {i}"} for i in range(MAX_RULES)]
    full = await admin.put(RULES, json={"rules": many, "before": []})
    assert full.status_code == 400 and "already" in full.json()["detail"]


def test_only_what_changed_on_a_rule_is_changed() -> None:
    before = [{"id": "a", "text": "Old", "enabled": True, "use_anyway": False}]
    stored = [{**before[0], "text": "New words"}]
    assert merge_rules(stored, before, [{**before[0], "enabled": False}]) == [
        {**stored[0], "enabled": False}
    ]
    assert merge_rules([], before, before) == []  # a teammate deleted it


# --- the worker can't be reached ----------------------------------------------------------------


async def test_nothing_waits_forever_when_the_worker_is_away(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
) -> None:
    arq_pool.enqueue_job.side_effect = ConnectionError("no redis")
    up = await admin.post(DOCS, files={"file": ("a.txt", b"Open at nine.")})
    assert up.status_code == 503
    assert [d["status"] for d in (await admin.get(DOCS)).json()] == ["failed"]
    qa = await admin.post(QA, json={"question": "Open?", "answer": "Yes."})
    assert qa.status_code == 201  # saved, and learned once the worker is back


async def test_saved_answers_nobody_learned_are_picked_up(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
    fake_embedder: object,  # noqa: F811
    worker_db: None,
) -> None:
    await admin.post(QA, json={"question": "Open?", "answer": "Yes."})
    await tasks.look_after_knowledge({})
    left = select(func.count()).select_from(KnowledgeItem).where(KnowledgeItem.embedding.is_(None))
    assert await db_session.scalar(left) == 0


async def test_a_file_name_with_a_zero_byte_is_no_crash(
    admin: AsyncClient,  # noqa: F811
    arq_pool: AsyncMock,  # noqa: F811
) -> None:
    body = (
        b'--X\r\nContent-Disposition: form-data; name="file"; filename="a\x00b.txt"\r\n\r\n'
        b"Open at nine.\r\n--X--\r\n"
    )
    r = await admin.post(
        DOCS, content=body, headers={"Content-Type": "multipart/form-data; boundary=X"}
    )
    assert r.status_code == 201 and r.json()["filename"] == "ab.txt"
