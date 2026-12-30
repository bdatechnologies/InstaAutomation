"""Turn uploaded documents and typed Q&A pairs into embedded, searchable knowledge items."""

import asyncio
import hashlib
import logging
import re
import time

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services.bot.embedder import get_embedder, to_bytes
from app.services.bot.file_text import SECTION, SECTION_WORDS, IngestError, extract_text
from app.services.bot.misses import clear_answered
from app.services.bot.version import bump_knowledge_version, lock_knowledge

__all__ = ["IngestError"]  # also used from here by the link and Help Center readers

logger = logging.getLogger(__name__)

MAX_CHUNKS_PER_DOC = 1_000
MAX_ITEMS_PER_PROJECT = 5_000
CHUNK_WORDS = 350
OVERLAP_WORDS = 60

_YAML_TOPICS_RE = re.compile(r"^topics:\s*$", re.MULTILINE)
_YAML_ITEM_RE = re.compile(r"(?=^\s{0,4}-\s+id:\s*)", re.MULTILINE)
# "source: app/api/.../route.ts" says where a topic came from in the code; customers never
# need it, and the bot would repeat it.
_YAML_SOURCE_RE = re.compile(r"^[ \t]*source:.*(?:\n|$)", re.MULTILINE)


def _chunk_yaml_topics(text: str, words: int, overlap: int) -> list[str] | None:
    """Split a YAML-style `topics:` knowledge base into one chunk per `- id:` entry."""
    match = _YAML_TOPICS_RE.search(text)
    if match is None:
        return None
    body = text[match.end() :]
    parts = [p.strip() for p in _YAML_ITEM_RE.split(body) if p.strip()]
    topics = [
        _YAML_SOURCE_RE.sub("", p).rstrip() for p in parts if re.match(r"^\s{0,4}-\s+id:\s*", p)
    ]
    if len(topics) < 2:
        return None
    chunks: list[str] = []
    max_topic_words = max(words * 2, words)
    for topic in topics:
        if len(topic.split()) <= max_topic_words:
            chunks.append(topic)
        else:
            chunks.extend(_chunk_paragraphs(topic, words=words, overlap=overlap))
    return chunks


_TOPIC_TITLE_RE = re.compile(r"^\s*topic:\s*(.+?)\s*$", re.MULTILINE)
_QUESTIONS_RE = re.compile(r"^(\s*)questions:\s*\n((?:\1\s+-\s+.+\n?)+)", re.MULTILINE)
MAX_PHRASINGS_PER_TOPIC = 15


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.strip()


def topic_phrasings(chunk: str) -> list[str]:
    """The title and listed questions of one `topics:` entry ("What works best?", ...).

    A whole topic is long, so a short question that the topic lists word for word can still
    rank below other topics. Searching these phrasings too (like a Q&A's phrasings) fixes that.
    """
    found: list[str] = []
    title = _TOPIC_TITLE_RE.search(chunk)
    if title:
        found.append(_unquote(title.group(1)))
    questions = _QUESTIONS_RE.search(chunk)
    if questions:
        for line in questions.group(2).splitlines():
            item = line.strip()
            if item.startswith("-"):
                found.append(_unquote(item[1:]))
    unique = list(dict.fromkeys(q for q in found if q))
    return unique[:MAX_PHRASINGS_PER_TOPIC]


def _chunk_paragraphs(text: str, words: int, overlap: int) -> list[str]:
    """Split text into ~`words`-word chunks along paragraph breaks, overlapping slightly."""
    paragraphs = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    chunks: list[str] = []
    current: list[str] = []
    for paragraph in filter(None, paragraphs):
        tokens = paragraph.split(" ")
        at = 0  # moving along, not cutting the list: that took 40 s for one 10 MB paragraph
        while at < len(tokens):
            room = words - len(current)
            current.extend(tokens[at : at + room])
            at += room
            if len(current) >= words:
                chunks.append(" ".join(current))
                current = current[-overlap:] if overlap else []
    if current and (not chunks or len(current) > overlap):
        chunks.append(" ".join(current))
    return chunks


def _chunk_sections(text: str, words: int, overlap: int, least: int) -> list[str]:
    """One chunk per marked section, so each is about one thing and easy to find. Sections of
    under `least` words share a chunk; a long one is split, each part under its own heading."""
    chunks: list[str] = []
    current: list[str] = []
    count = 0

    def flush() -> None:
        nonlocal current, count
        if current:
            chunks.append("\n".join(current))
        current, count = [], 0

    for section in filter(None, (s.strip() for s in text.split(SECTION))):
        size = len(section.split())
        if count >= least or count + size > words:
            flush()
        if size > words:
            heading = section.split("\n", 1)[0]
            heading = heading if len(heading.split()) <= SECTION_WORDS else ""
            for i, part in enumerate(_chunk_paragraphs(section, words=words, overlap=overlap)):
                chunks.append(f"{heading}\n{part}" if i and heading else part)
            continue
        current += [line.strip() for line in section.splitlines() if line.strip()]
        count += size
    flush()
    return chunks


MAX_CHUNK_CHARS = 8_000  # about three times a normal part
UNSPACED_CHARS = 1_000


def _split_unspaced(chunk: str) -> list[str]:
    """Counting words finds no place to cut text without spaces: Japanese, or 10 MB of pasted
    code, which the bot would then carry whole into every answer. Cut that by its letters."""
    if len(chunk) <= UNSPACED_CHARS:
        return [chunk]
    if len(chunk) <= MAX_CHUNK_CHARS and len(chunk) < 40 * len(chunk.split()):
        return [chunk]
    return [chunk[i : i + UNSPACED_CHARS] for i in range(0, len(chunk), UNSPACED_CHARS)]


def chunk_text(text: str, words: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[str]:
    """Split YAML `topics:` knowledge bases by topic, a file with marked sections by section,
    and anything else by ~`words` words."""
    return [part for c in _chunk(text, words, overlap) for part in _split_unspaced(c)]


def _chunk(text: str, words: int, overlap: int) -> list[str]:
    yaml_chunks = _chunk_yaml_topics(text, words=words, overlap=overlap)
    if yaml_chunks is not None:
        return yaml_chunks
    if SECTION in text:
        chunks = _chunk_sections(text, words, overlap, least=min(SECTION_WORDS, words))
        if len(chunks) > MAX_CHUNKS_PER_DOC:  # a very long file: fuller chunks, so it still fits
            chunks = _chunk_sections(text, words, overlap, least=words)
        return chunks
    return _chunk_paragraphs(text, words=words, overlap=overlap)


async def _item_count(db: AsyncSession, project_id: int, but_not_doc: int | None = None) -> int:
    query = (
        select(func.count())
        .select_from(KnowledgeItem)
        .where(KnowledgeItem.project_id == project_id)
    )
    if but_not_doc is not None:
        query = query.where(KnowledgeItem.doc_id.is_distinct_from(but_not_doc))
    return int(await db.scalar(query) or 0)


_TOO_MANY = (
    f"This project would exceed {MAX_ITEMS_PER_PROJECT} knowledge entries. "
    "Delete some documents first."
)


async def still_there(db: AsyncSession, doc_id: int) -> KnowledgeDoc | None:
    """The document as it is now: reading one takes a while, and people keep working."""
    return await db.scalar(
        select(KnowledgeDoc)
        .where(KnowledgeDoc.id == doc_id)
        .execution_options(populate_existing=True)
    )


LEARN_AT_ONCE = 40
NOT_UPDATED = "Not updated, the bot still uses the older version. "


async def learn_parts(db: AsyncSession, doc_id: int, chunks: list[str]) -> np.ndarray | None:
    """One vector per part, or None if the document was deleted meanwhile: a long one takes
    minutes, and others are waiting for their turn."""
    found: list[np.ndarray] = []
    for start in range(0, len(chunks), LEARN_AT_ONCE):
        here = select(KnowledgeDoc.id).where(KnowledgeDoc.id == doc_id)
        if start and await db.scalar(here) is None:
            return None
        part = chunks[start : start + LEARN_AT_ONCE]
        found.append(await asyncio.to_thread(get_embedder().embed, part, "passage"))
    return np.vstack(found)


async def give_up_on_file(db: AsyncSession, doc: KnowledgeDoc, message: str) -> None:
    """The file couldn't be used (caller commits). If it was a newer version of one the bot
    already knows, the bot keeps the older version and the page says so."""
    kept = await db.scalar(
        select(func.count()).select_from(KnowledgeItem).where(KnowledgeItem.doc_id == doc.id)
    )
    doc.content = None
    if kept:
        doc.status, doc.chunk_count = "ready", int(kept)
        doc.error = NOT_UPDATED + message
    else:
        doc.status, doc.error = "failed", message


async def ingest_document(db: AsyncSession, doc_id: int, new_name: str | None = None) -> None:
    """Read an uploaded file. `new_name`: it replaces the document's older version, which the
    bot keeps using until the new one has been read."""
    doc = await db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.id == doc_id))
    if doc is None or doc.status != "processing" or doc.content is None:
        return
    project = await db.scalar(select(Project).where(Project.id == doc.project_id))
    if project is None:
        return
    content = doc.content
    problem = ""
    try:
        filename = new_name or doc.filename
        # Both in a thread: a long file must not hold up the bot's answers to customers.
        text = await asyncio.to_thread(extract_text, filename, content)
        chunks = await asyncio.to_thread(chunk_text, text)
        if not chunks:
            raise IngestError("No text found in this file. Pictures and scans can't be read.")
        if len(chunks) > MAX_CHUNKS_PER_DOC:
            raise IngestError(
                f"Document is too long ({len(chunks)} sections; the limit is "
                f"{MAX_CHUNKS_PER_DOC}). Split it into smaller files."
            )
        if await _item_count(db, project.id, doc.id) + len(chunks) > MAX_ITEMS_PER_PROJECT:
            raise IngestError(_TOO_MANY)
        learned = await learn_parts(db, doc_id, chunks)
        if learned is None:
            return
        vectors = learned
        phrasings = [topic_phrasings(c) for c in chunks]
        flat = [q for qs in phrasings for q in qs]
        phrase_vectors = (
            await asyncio.to_thread(get_embedder().embed, flat, "query") if flat else None
        )
    except IngestError as exc:
        problem = str(exc)

    await lock_knowledge(db, project)
    now = await still_there(db, doc_id)
    if now is None or now.status != "processing" or now.content != content:
        await db.commit()  # deleted, or a newer file came meanwhile: that one's own job reads it
        return
    # Counted again: other files may have finished while this one was being learned.
    if not problem and (
        await _item_count(db, project.id, doc_id) + len(chunks) > MAX_ITEMS_PER_PROJECT
    ):
        problem = _TOO_MANY
    if problem:
        await give_up_on_file(db, now, problem)
        await db.commit()
        return

    await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id == doc.id))
    doc.filename = filename
    doc.content_hash = hashlib.sha256(content).hexdigest()  # the same file again is noticed
    now_ms = int(time.time() * 1000)
    start = 0
    for chunk, vector, qs in zip(chunks, vectors, phrasings, strict=True):
        # The chunk's own vector first, then one per listed question (all point to the chunk).
        rows = [vector[None, :]]
        if qs and phrase_vectors is not None:
            rows.append(phrase_vectors[start : start + len(qs)])
            start += len(qs)
        db.add(
            KnowledgeItem(
                project_id=project.id,
                kind="chunk",
                doc_id=doc.id,
                text=chunk,
                embedding=to_bytes(np.vstack(rows)),
                updated_at_ms=now_ms,
            )
        )
    doc.status, doc.chunk_count, doc.content, doc.error = "ready", len(chunks), None, None
    await bump_knowledge_version(db, project)
    await db.commit()
    logger.info("ingested %s into %d chunks for project %d", doc.filename, len(chunks), project.id)


EMBED_BATCH = 100  # saved after each batch, so a huge paste never starts over
RECENT = 20

_learning: dict[int, asyncio.Lock] = {}
_next_in_line: set[int] = set()


async def embed_pending_items(db: AsyncSession, project_id: int) -> int:
    """Embed Q&A pairs that were added or edited since the last pass. Returns how many.

    One pass per project at a time: a paste arrives in parts, and each part asks for a pass.
    One may wait (for what the running pass has missed); any more would find nothing to do."""
    if project_id in _next_in_line:
        return 0
    lock = _learning.setdefault(project_id, asyncio.Lock())
    _next_in_line.add(project_id)
    try:
        await lock.acquire()
    finally:
        _next_in_line.discard(project_id)
    try:
        total = 0
        while done := await _embed_batch(db, project_id, EMBED_BATCH):
            total += done
        return total
    finally:
        lock.release()


async def embed_recent_items(db: AsyncSession, project_id: int) -> int:
    """The newest few only, for a test that must answer now: a Q&A saved a second ago counts,
    thousands pasted at once are left to `embed_pending_items`."""
    return await _embed_batch(db, project_id, RECENT)


async def _embed_batch(db: AsyncSession, project_id: int, limit: int) -> int:
    rows = (
        await db.execute(
            select(
                KnowledgeItem.id,
                KnowledgeItem.question,
                KnowledgeItem.alt_questions,
                KnowledgeItem.answer,
                KnowledgeItem.audience,
                KnowledgeItem.updated_at_ms,
            )
            .where(
                KnowledgeItem.project_id == project_id,
                KnowledgeItem.kind == "qa",
                KnowledgeItem.embedding.is_(None),
            )
            .order_by(KnowledgeItem.id.desc())
            .limit(limit)
        )
    ).all()
    if not rows:
        return 0
    phrasings = [
        [p.strip() for p in (r.question or "", *(r.alt_questions or [])) if p and p.strip()]
        for r in rows
    ]
    embedder = get_embedder()
    question_vectors = await asyncio.to_thread(
        embedder.embed, [p for ps in phrasings for p in ps], "query"
    )
    # The whole Q&A as a passage too, so facts inside answers can be found.
    answer_vectors = await asyncio.to_thread(
        embedder.embed, [f"{r.question}\n{r.answer}" for r in rows], "passage"
    )
    project = await db.scalar(select(Project).where(Project.id == project_id))
    if project is None:
        return 0
    await lock_knowledge(db, project)
    saved = 0
    start = 0
    for row, ps, answer_vector in zip(rows, phrasings, answer_vectors, strict=True):
        vectors = np.vstack([question_vectors[start : start + len(ps)], answer_vector[None, :]])
        start += len(ps)
        result = await db.execute(
            update(KnowledgeItem)
            .where(
                KnowledgeItem.id == row.id,
                # Edited (or deleted) meanwhile: these vectors are of the old words.
                KnowledgeItem.updated_at_ms == row.updated_at_ms,
            )
            .values(embedding=to_bytes(vectors))
            .returning(KnowledgeItem.id)
        )
        saved += result.scalar() is not None
    await clear_answered(
        db,
        project_id,
        [ps for r, ps in zip(rows, phrasings, strict=True) if r.audience == "everyone"],
    )
    await bump_knowledge_version(db, project)
    await db.commit()
    return saved
