"""Knowledge-base management for the selected project's chatbot."""

import hashlib
import logging
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from arq.jobs import Job
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.deps import get_project, require_ai
from app.core.database import get_db
from app.core.text import storable
from app.models.help import HelpArticle
from app.models.knowledge import BotMiss, BotReplyLog, KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services.audit import audited
from app.services.bot import guidance
from app.services.bot.crawler import validate_public_url
from app.services.bot.file_text import SUPPORTED_EXTENSIONS, unsupported_message
from app.services.bot.health import bot_health
from app.services.bot.ingest import MAX_ITEMS_PER_PROJECT, give_up_on_file
from app.services.bot.misses import all_miss_groups, question_key
from app.services.bot.version import bump_knowledge_version, lock_knowledge

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
TEST_TIMEOUT_SECONDS = 30


class QAIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    alt_questions: list[str] = Field(default_factory=list, max_length=20)
    answer: str = Field(min_length=1, max_length=4000)
    audience: Literal["everyone", "signed_in", "team"] = "everyone"


class QAEdit(QAIn):
    # `updated_at_ms` of the version being edited, so a teammate's newer one isn't overwritten.
    seen_ms: int | None = None


class SitePageIn(BaseModel):
    url: str = Field(min_length=1, max_length=1024)
    include: bool


class QABulkIn(BaseModel):
    items: list[QAIn] = Field(min_length=1, max_length=200)


class MissGroupIn(BaseModel):
    key: str = Field(min_length=1, max_length=256)
    keys: list[str] = Field(default_factory=list, max_length=1000)  # its other wordings


class SuggestIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class TestTurn(BaseModel):
    role: Literal["lead", "bot"]
    text: str = Field(max_length=4000)


class TestIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    earlier: list[TestTurn] = Field(default_factory=list, max_length=10)


class URLIn(BaseModel):
    url: str = Field(min_length=1, max_length=1024)
    # Also learn every page under this link (a help site), found and kept in sync automatically.
    whole_site: bool = True


async def _enqueue(request: Request, function: str, *args: Any) -> Job:
    pool = getattr(request.app.state, "arq", None)
    try:
        job: Job | None = await pool.enqueue_job(function, *args) if pool is not None else None
    except (RedisError, OSError):
        job = None
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background worker is unavailable; try again shortly.",
        )
    return job


async def _learn(request: Request, project: Project) -> None:
    """Have the worker learn the Q&As just saved. They are saved either way: if the worker can't
    be told now, `look_after_knowledge` finds them within a minute."""
    try:
        await _enqueue(request, "embed_knowledge_job", project.id)
    except HTTPException:
        logger.warning("could not start learning Q&As of project %s", project.id)


async def _read(
    request: Request, db: AsyncSession, doc: KnowledgeDoc, function: str, *args: Any
) -> None:
    """Have the worker read this file or link. If it can't be told, the page says so instead of
    showing "Syncing" forever."""
    try:
        await _enqueue(request, function, doc.id, *args)
    except HTTPException:
        await give_up_on_file(db, doc, "It couldn't be read right now. Try again in a minute.")
        await db.commit()
        raise


DAY_MS = 86_400_000
STATS_DAYS = 90  # ratings and "not used lately" look this far back


def _qa_out(
    item: KnowledgeItem, stats: dict[str, int] | None = None, indexed: bool | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": item.id,
        "question": item.question,
        "alt_questions": item.alt_questions,
        "answer": item.answer,
        "audience": item.audience or "everyone",
        "indexed": item.embedding is not None if indexed is None else indexed,
        "updated_at_ms": item.updated_at_ms,
    }
    if stats is not None:
        out.update(stats)
    return out


async def _qa_stats(
    db: AsyncSession, project: Project, items: list[KnowledgeItem], now_ms: int
) -> dict[int, dict[str, int]]:
    """Per Q&A, over the last STATS_DAYS days: how often the bot used it, how customers rated
    those replies, when it was last used, and whether it has gone unused (stale)."""
    since = now_ms - STATS_DAYS * DAY_MS
    stats = {
        i.id: {"uses": 0, "solved": 0, "not_solved": 0, "last_used_at_ms": 0, "stale": 0}
        for i in items
    }
    rows = await db.execute(
        select(BotReplyLog.qa_ids, BotReplyLog.feedback, BotReplyLog.created_at_ms).where(
            BotReplyLog.project_id == project.id,
            BotReplyLog.kind == "answer",
            BotReplyLog.created_at_ms >= since,
        )
    )
    for qa_ids, feedback, at in rows:
        for qa_id in set(qa_ids or []):
            s = stats.get(qa_id)
            if s is None:
                continue
            s["uses"] += 1
            s["solved"] += feedback == "solved"
            s["not_solved"] += feedback == "not_solved"
            s["last_used_at_ms"] = max(s["last_used_at_ms"], int(at))
    for item in items:
        s = stats[item.id]
        # Stale: unchanged for STATS_DAYS and never used in that time. New Q&As get a chance.
        s["stale"] = int(s["uses"] == 0 and item.updated_at_ms < since)
    return stats


def _clean_alts(alts: list[str], question: str) -> list[str]:
    seen = {question.strip().lower()}
    out = []
    for alt in alts:
        alt = alt.strip()[:500]
        if alt and alt.lower() not in seen:
            seen.add(alt.lower())
            out.append(alt)
    return out


async def _saved_wordings(
    db: AsyncSession, project: Project, audience: str
) -> dict[str, tuple[int, str, str]]:
    """Every way a saved Q&A for this audience is asked -> its id, question and answer."""
    rows = await db.execute(
        select(
            KnowledgeItem.id,
            KnowledgeItem.question,
            KnowledgeItem.alt_questions,
            KnowledgeItem.answer,
        )
        .where(
            KnowledgeItem.project_id == project.id,
            KnowledgeItem.kind == "qa",
            KnowledgeItem.audience == audience,
        )
        .order_by(KnowledgeItem.id)
    )
    saved: dict[str, tuple[int, str, str]] = {}
    for item_id, question, alts, answer in rows:
        for way in (question, *(alts or [])):
            saved.setdefault(question_key(way or ""), (item_id, question or "", answer or ""))
    saved.pop("", None)
    return saved


async def _check_qa(
    db: AsyncSession, project: Project, body: QAIn, item: KnowledgeItem | None = None
) -> None:
    """Refuse a blank Q&A, and a question that is saved already: with two answers to the same
    question, which one a customer gets would be chance."""
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Write both a question and an answer."
        )
    key = question_key(body.question)
    if (
        item is not None
        and question_key(item.question or "") == key
        and item.audience == body.audience
    ):
        return  # only its answer changes
    other = (await _saved_wordings(db, project, body.audience)).get(key)
    if other is not None and (item is None or other[0] != item.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This question is already saved under “{_brief(other[1])}”, with the answer "
            f"“{_brief(other[2])}”. Edit that one instead.",
        )


def _brief(text: str) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= 80 else f"{clean[:79]}…"


async def _get_qa(db: AsyncSession, project: Project, item_id: int) -> KnowledgeItem:
    item = await db.scalar(
        select(KnowledgeItem).where(
            KnowledgeItem.id == item_id,
            KnowledgeItem.project_id == project.id,
            KnowledgeItem.kind == "qa",
        )
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Q&A not found")
    return item


@router.get("/qa")
async def list_qa(
    db: AsyncSession = Depends(get_db), project: Project = Depends(get_project)
) -> list[dict[str, Any]]:
    # Only whether it has an embedding: those are several megabytes for a few thousand Q&As.
    found = (
        await db.execute(
            select(KnowledgeItem, KnowledgeItem.embedding.is_not(None))
            .where(KnowledgeItem.project_id == project.id, KnowledgeItem.kind == "qa")
            .order_by(desc(KnowledgeItem.id))
            .options(defer(KnowledgeItem.embedding))
        )
    ).all()
    stats = await _qa_stats(db, project, [i for i, _ in found], int(time.time() * 1000))
    return [_qa_out(i, stats[i.id], bool(indexed)) for i, indexed in found]


@router.post("/qa", status_code=status.HTTP_201_CREATED)
async def create_qa(
    body: QAIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    await lock_knowledge(db, project)
    await _check_qa(db, project, body)
    count = await db.scalar(
        select(func.count()).select_from(KnowledgeItem).where(
            KnowledgeItem.project_id == project.id
        )
    )
    if int(count or 0) >= MAX_ITEMS_PER_PROJECT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"This project already has {MAX_ITEMS_PER_PROJECT} knowledge entries.",
        )
    item = KnowledgeItem(
        project_id=project.id,
        kind="qa",
        question=body.question.strip(),
        alt_questions=_clean_alts(body.alt_questions, body.question),
        answer=body.answer.strip(),
        audience=body.audience,
        updated_at_ms=int(time.time() * 1000),
    )
    db.add(item)
    await db.commit()
    await _learn(request, project)
    return _qa_out(item)


@router.post("/qa/bulk", status_code=status.HTTP_201_CREATED)
async def create_qa_bulk(
    body: QABulkIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    await lock_knowledge(db, project)
    now_ms = int(time.time() * 1000)
    created: list[KnowledgeItem] = []
    skipped: list[dict[str, Any]] = []  # asked already, here or in the project
    saved = {a: await _saved_wordings(db, project, a) for a in {i.audience for i in body.items}}
    for entry in body.items:
        q = entry.question.strip()
        a = entry.answer.strip()
        if not q or not a:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Each Q&A must have a non-empty question and answer.",
            )
        key = question_key(q)
        other = saved[entry.audience].get(key)
        if other is not None:
            same = question_key(other[2]) == question_key(a)
            skipped.append({"question": q, "same_answer": same})
            continue
        if key:
            saved[entry.audience][key] = (0, q, a)
        created.append(
            KnowledgeItem(
                project_id=project.id,
                kind="qa",
                question=q,
                alt_questions=_clean_alts(entry.alt_questions, q),
                answer=a,
                audience=entry.audience,
                updated_at_ms=now_ms,
            )
        )
    if created:
        count = await db.scalar(
            select(func.count()).select_from(KnowledgeItem).where(
                KnowledgeItem.project_id == project.id
            )
        )
        if int(count or 0) + len(created) > MAX_ITEMS_PER_PROJECT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"This project would exceed {MAX_ITEMS_PER_PROJECT} knowledge entries.",
            )
        db.add_all(created)
        await db.commit()
        await _learn(request, project)
    return {
        "created": len(created),
        "items": [_qa_out(i) for i in created],
        "skipped": skipped,
    }


@router.patch("/qa/{item_id}")
async def update_qa(
    item_id: int,
    body: QAEdit,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    await lock_knowledge(db, project)
    item = await _get_qa(db, project, item_id)
    if body.seen_ms is not None and body.seen_ms != item.updated_at_ms:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Someone else changed this answer while you were editing it. It now says "
            f"“{_brief(item.answer or '').rstrip('.')}”. Copy your text, press Cancel, and open it again.",
        )
    await _check_qa(db, project, body, item)
    item.question = body.question.strip()
    item.alt_questions = _clean_alts(body.alt_questions, body.question)
    item.answer = body.answer.strip()
    item.audience = body.audience
    item.embedding = None
    item.updated_at_ms = max(int(time.time() * 1000), item.updated_at_ms + 1)
    await bump_knowledge_version(db, project)
    await db.commit()
    await _learn(request, project)
    return _qa_out(item)


@router.delete(
    "/qa/{item_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(audited("Deleted a saved answer"))],
)
async def delete_qa(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    await lock_knowledge(db, project)
    await db.delete(await _get_qa(db, project, item_id))
    await bump_knowledge_version(db, project)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Knowledge docs that belong to Help Center articles (edited and removed from the Help Center).
_HELP_DOCS = select(HelpArticle.knowledge_doc_id).where(HelpArticle.knowledge_doc_id.is_not(None))


def _doc_out(doc: KnowledgeDoc, pages: list[KnowledgeDoc] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": doc.id,
        "filename": doc.filename,
        "source_url": doc.source_url,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "error": doc.error,
        "created_at_ms": doc.created_at_ms,
        "last_synced_at_ms": doc.last_synced_at_ms,
        "whole_site": doc.whole_site,
    }
    if doc.whole_site:
        found = pages or []
        out["pages"] = [
            {
                "id": p.id,
                "title": p.filename,
                "url": p.source_url,
                "status": p.status,
                "chunk_count": p.chunk_count,
                "error": p.error,
            }
            for p in found
        ]
        out["skipped_pages"] = list(doc.skipped_urls or [])
        out["chunk_count"] = doc.chunk_count + sum(p.chunk_count for p in found)
    return out


@router.get("/docs")
async def list_docs(
    db: AsyncSession = Depends(get_db), project: Project = Depends(get_project)
) -> list[dict[str, Any]]:
    docs = (
        await db.scalars(
            select(KnowledgeDoc)
            .where(KnowledgeDoc.project_id == project.id, KnowledgeDoc.id.not_in(_HELP_DOCS))
            .order_by(desc(KnowledgeDoc.id))
            .options(defer(KnowledgeDoc.content))  # a file still being read, up to 10 MB
        )
    ).all()
    # A site's pages are listed inside the site, in the order they were found.
    pages: dict[int, list[KnowledgeDoc]] = {}
    for d in sorted(docs, key=lambda d: d.id):
        if d.site_id is not None:
            pages.setdefault(d.site_id, []).append(d)
    return [_doc_out(d, pages.get(d.id)) for d in docs if d.site_id is None]


def _short_name(path: str) -> str:
    """The file's own name, cut to fit but still with its ending (.pdf)."""
    name = storable(path).rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem, dot, ending = name.rpartition(".")
    return f"{stem[: 255 - len(ending)]}.{ending}" if dot and len(ending) < 10 else name[:256]


@router.post("/docs", status_code=status.HTTP_201_CREATED)
async def upload_doc(
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    filename = _short_name(file.filename or "document")
    if not filename.lower().endswith(SUPPORTED_EXTENSIONS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=unsupported_message(filename),
        )
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File exceeds 10 MB"
        )
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File is empty")
    digest = hashlib.sha256(content).hexdigest()
    await lock_knowledge(db, project)
    twin = await db.scalar(
        select(KnowledgeDoc)
        .where(
            KnowledgeDoc.project_id == project.id,
            KnowledgeDoc.source_url.is_(None),
            KnowledgeDoc.status != "failed",
            KnowledgeDoc.id.not_in(_HELP_DOCS),
            or_(
                func.lower(KnowledgeDoc.filename) == filename.lower(),
                KnowledgeDoc.content_hash == digest,
            ),
        )
        .limit(1)
    )
    if twin is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"“{twin.filename}” is already here. For a newer version, press Update file "
            "next to it.",
        )
    doc = KnowledgeDoc(
        project_id=project.id,
        filename=filename,
        content=content,
        content_hash=digest,
        status="processing",
        created_at_ms=int(time.time() * 1000),
    )
    db.add(doc)
    await db.commit()
    await _read(request, db, doc, "ingest_document_job")
    return _doc_out(doc)


@router.post("/urls", status_code=status.HTTP_201_CREATED)
async def add_url(
    body: URLIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    try:
        clean_url = validate_public_url(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await lock_knowledge(db, project)
    existing = await db.scalar(
        select(KnowledgeDoc).where(
            KnowledgeDoc.project_id == project.id,
            KnowledgeDoc.source_url == clean_url,
            KnowledgeDoc.id.not_in(_HELP_DOCS),  # a Help Center article's own copy stays its own
        )
    )
    if existing is not None:
        existing.status = "processing"
        existing.error = None
        if existing.site_id is None and body.whole_site:
            existing.whole_site = True
        await db.commit()
        await _read(request, db, existing, "sync_url_doc_job")
        return _doc_out(existing)

    parts = urlsplit(clean_url)
    display = f"{parts.netloc}{parts.path}".rstrip("/")[:256]
    doc = KnowledgeDoc(
        project_id=project.id,
        filename=display,
        source_url=clean_url,
        whole_site=body.whole_site,
        status="processing",
        created_at_ms=int(time.time() * 1000),
    )
    db.add(doc)
    await db.commit()
    await _read(request, db, doc, "sync_url_doc_job")
    return _doc_out(doc)


@router.post("/docs/{doc_id}/sync")
async def sync_doc_now(
    doc_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    await lock_knowledge(db, project)
    doc = await db.scalar(
        select(KnowledgeDoc).where(
            KnowledgeDoc.id == doc_id,
            KnowledgeDoc.project_id == project.id,
            KnowledgeDoc.id.not_in(_HELP_DOCS),  # Help Center articles are managed there
        )
    )
    if doc is None or not doc.source_url:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Synced URL not found"
        )
    doc.status = "processing"
    doc.error = None
    await db.commit()
    await _read(request, db, doc, "sync_url_doc_job")
    return _doc_out(doc)


@router.post("/docs/{doc_id}/replace")
async def replace_doc(
    doc_id: int,
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    await lock_knowledge(db, project)
    doc = await db.scalar(
        select(KnowledgeDoc).where(
            KnowledgeDoc.id == doc_id,
            KnowledgeDoc.project_id == project.id,
            KnowledgeDoc.id.not_in(_HELP_DOCS),  # Help Center articles are managed there
        )
    )
    if doc is None or doc.source_url:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded document not found"
        )
    filename = _short_name(file.filename or "document")
    if not filename.lower().endswith(SUPPORTED_EXTENSIONS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=unsupported_message(filename),
        )
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File exceeds 10 MB"
        )
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File is empty")

    # The bot keeps the older version until the new file has been read.
    if not doc.chunk_count:
        doc.filename = filename  # nothing older to keep
    doc.content = content
    doc.status = "processing"
    doc.error = None
    await db.commit()
    await _read(request, db, doc, "ingest_document_job", filename)
    return _doc_out(doc)


@router.post("/docs/{doc_id}/pages")
async def set_site_page(
    doc_id: int,
    body: SitePageIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Untick a page of a whole-site link (drop it, and keep it out of future syncs), or tick a
    page that was unticked before (read it again)."""
    await lock_knowledge(db, project)
    site = await db.scalar(
        select(KnowledgeDoc).where(
            KnowledgeDoc.id == doc_id,
            KnowledgeDoc.project_id == project.id,
            KnowledgeDoc.whole_site.is_(True),
            KnowledgeDoc.site_id.is_(None),
        )
    )
    if site is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Website not found")
    skipped = list(site.skipped_urls or [])
    page = await db.scalar(
        select(KnowledgeDoc).where(
            KnowledgeDoc.site_id == site.id, KnowledgeDoc.source_url == body.url
        )
    )
    if not body.include:
        if page is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found")
        await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id == page.id))
        await db.delete(page)
        if body.url not in skipped:
            site.skipped_urls = [*skipped, body.url]
        await bump_knowledge_version(db, project)
        await db.commit()
    else:
        # Only a page that was unticked can come back: never an address typed in here.
        if body.url not in skipped:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found")
        site.skipped_urls = [u for u in skipped if u != body.url]
        if page is None:
            parts = urlsplit(body.url)
            page = KnowledgeDoc(
                project_id=project.id,
                site_id=site.id,
                filename=f"{parts.netloc}{parts.path}".rstrip("/")[:256],
                source_url=body.url,
                status="processing",
                created_at_ms=int(time.time() * 1000),
            )
            db.add(page)
        await db.commit()
        await _read(request, db, page, "sync_url_doc_job")
    pages = (
        await db.scalars(
            select(KnowledgeDoc).where(KnowledgeDoc.site_id == site.id).order_by(KnowledgeDoc.id)
        )
    ).all()
    return _doc_out(site, list(pages))


@router.delete(
    "/docs/{doc_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(audited("Deleted a knowledge document"))],
)
async def delete_doc(
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    await lock_knowledge(db, project)
    doc = await db.scalar(
        select(KnowledgeDoc).where(
            KnowledgeDoc.id == doc_id,
            KnowledgeDoc.project_id == project.id,
            KnowledgeDoc.id.not_in(_HELP_DOCS),  # Help Center articles are managed there
        )
    )
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    pages = select(KnowledgeDoc.id).where(KnowledgeDoc.site_id == doc.id)
    await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id.in_(pages)))
    await db.execute(delete(KnowledgeDoc).where(KnowledgeDoc.site_id == doc.id))
    await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id == doc.id))
    await db.delete(doc)
    await bump_knowledge_version(db, project)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/misses")
async def list_misses(
    db: AsyncSession = Depends(get_db), project: Project = Depends(get_project)
) -> list[dict[str, Any]]:
    misses = await db.scalars(
        select(BotMiss)
        .where(BotMiss.project_id == project.id)
        .order_by(desc(BotMiss.id))
        .limit(100)
    )
    return [
        {
            "id": m.id,
            "question": m.question,
            "best_score": round(m.best_score, 3),
            "channel": m.channel,
            "created_at_ms": m.created_at_ms,
        }
        for m in misses
    ]


@router.delete("/misses/{miss_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_miss(
    miss_id: int,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    await db.execute(
        delete(BotMiss).where(BotMiss.id == miss_id, BotMiss.project_id == project.id)
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/health")
async def get_bot_health(
    days: int = Query(7, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Answer rate and most-used knowledge for the last `days` days."""
    return await bot_health(db, project, int(time.time() * 1000), days)


@router.get("/misses/groups")
async def list_miss_groups(
    response: Response,
    limit: int = Query(100, ge=1, le=5000),
    q: str = Query("", max_length=200),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> list[dict[str, Any]]:
    """Unanswered questions grouped by question, most-asked first; hides "not relevant" ones.
    The headers say how many there are in all, and how many the search found."""
    groups = await all_miss_groups(db, project.id)
    response.headers["X-Total-Count"] = str(len(groups))
    if words := q.strip().lower():
        groups = [
            g for g in groups if any(words in p.lower() for p in (g["question"], *g["phrasings"]))
        ]
    response.headers["X-Found-Count"] = str(len(groups))
    return groups[:limit]


@router.post("/misses/groups/dismiss", status_code=status.HTTP_204_NO_CONTENT)
async def dismiss_miss_group(
    body: MissGroupIn,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    """Clear a group (e.g. after answering it). The question shows up again if asked again."""
    await db.execute(
        delete(BotMiss).where(
            BotMiss.project_id == project.id,
            BotMiss.question_key.in_({body.key, *body.keys}),
            BotMiss.ignored.is_(False),
        )
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/misses/groups/ignore", status_code=status.HTTP_204_NO_CONTENT)
async def ignore_miss_group(
    body: MissGroupIn,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    """Mark a question not relevant: hidden now and whenever it's asked again."""
    await db.execute(
        update(BotMiss)
        .where(
            BotMiss.project_id == project.id,
            BotMiss.question_key.in_({body.key, *body.keys}),
        )
        .values(ignored=True)
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/suggest")
async def suggest_answer(
    body: SuggestIn,
    request: Request,
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Draft an answer to a question from the project's knowledge (runs on the worker)."""
    require_ai(project.ai_writing, "Knowledge and the Help Center")
    job = await _enqueue(request, "suggest_answer_job", project.id, body.question.strip())
    try:
        result: dict[str, Any] = await job.result(timeout=TEST_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Drafting took too long. Try again in a minute.",
        ) from exc
    return result


@router.post("/test")
async def test_bot(
    body: TestIn,
    request: Request,
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Ask the bot a question without sending anything (runs on the worker, which has the model)."""
    earlier = [turn.model_dump() for turn in body.earlier]
    job = await _enqueue(request, "test_bot_answer", project.id, body.question.strip(), earlier)
    try:
        result: dict[str, Any] = await job.result(timeout=TEST_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="The bot took too long to answer. If you just deployed, the model may "
            "still be loading; try again in a minute.",
        ) from exc
    return result


# --- guidance rules and batch testing ----------------------------------------------------------


class RuleIn(BaseModel):
    id: str = Field(default="", max_length=40)
    text: str = Field(min_length=1, max_length=guidance.MAX_RULE_CHARS)
    enabled: bool = True
    use_anyway: bool = False  # the team keeps a rule despite a possible clash


class GuidanceIn(BaseModel):
    rules: list[RuleIn] = Field(max_length=guidance.MAX_RULES)
    # The rules as this page last saw them, so a rule a teammate just saved isn't lost.
    before: list[RuleIn] | None = Field(default=None, max_length=guidance.MAX_RULES)


class RuleCheckIn(BaseModel):
    id: str = Field(default="", max_length=40)
    text: str = Field(min_length=1, max_length=guidance.MAX_RULE_CHARS)


class BatchIn(BaseModel):
    questions: list[str] = Field(min_length=1, max_length=200)


@router.get("/guidance")
async def get_guidance(project: Project = Depends(get_project)) -> dict[str, Any]:
    return {
        "rules": guidance.clean_rules(list(project.bot_guidance or [])),
        "test_questions": list(project.bot_test_questions or []),
        "max_rules": guidance.MAX_RULES,
        "max_questions": guidance.MAX_TEST_QUESTIONS,
    }


@router.put("/guidance")
async def save_guidance(
    body: GuidanceIn,
    project: Project = Depends(get_project),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    await lock_knowledge(db, project)
    stored = list(project.bot_guidance or [])
    rules = [r.model_dump() for r in body.rules]
    if body.before is not None:
        rules = guidance.merge_rules(
            guidance.clean_rules(stored), [r.model_dump() for r in body.before], rules
        )
    if len(rules) > guidance.MAX_RULES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"There are {guidance.MAX_RULES} rules already. Delete one first.",
        )
    project.bot_guidance = guidance.clean_rules(rules, stored=stored)
    await db.commit()
    return {"rules": project.bot_guidance}


@router.post("/guidance/check")
async def check_guidance(
    body: RuleCheckIn,
    request: Request,
    project: Project = Depends(get_project),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Does this rule state a fact the knowledge contradicts? (runs on the worker)

    With the rule's `id`, the outcome is saved on the rule: a clashing rule is paused (the bot
    leaves it out) until it's edited, checked again, or kept with "Use anyway"."""
    text = body.text.strip()
    if not project.ai_chatbot:  # rules are for AI, and so is checking them
        return {"status": "ai_off", "message": "", "source": "",
                "rules": guidance.clean_rules(list(project.bot_guidance or []))}
    job = await _enqueue(request, "check_guidance_job", project.id, text)
    try:
        result: dict[str, Any] = await job.result(timeout=TEST_TIMEOUT_SECONDS)
    except TimeoutError:
        result = {"status": "error", "message": "", "source": ""}
    if body.id:
        await lock_knowledge(db, project)  # a save may have landed while the check ran
        rules = guidance.record_check(list(project.bot_guidance or []), body.id, text, result)
        if rules is not None:
            project.bot_guidance = rules
        await db.commit()
    return {**result, "rules": guidance.clean_rules(list(project.bot_guidance or []))}


@router.get("/batch-test")
async def get_batch_test(project: Project = Depends(get_project)) -> dict[str, Any]:
    return {"run": await guidance.get_batch(project.id)}


@router.post("/batch-test", status_code=status.HTTP_202_ACCEPTED)
async def start_batch_test(
    body: BatchIn,
    request: Request,
    project: Project = Depends(get_project),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Save the question list and run it through the bot in the background."""
    questions = guidance.clean_questions(body.questions)
    if not questions:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail="Add at least one question.")
    await lock_knowledge(db, project)
    current = await guidance.get_batch(project.id)
    if current and current.get("state") == "running":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="A test is already running. Stop it or wait for it to finish.")
    project.bot_test_questions = questions
    run = guidance.new_batch(questions)
    await guidance.set_batch(project.id, run)  # before the lock is given back
    await db.commit()
    try:
        await _enqueue(request, "batch_test_job", project.id, run["id"])
    except HTTPException:
        await guidance.clear_batch(project.id)
        raise
    return {"run": run}


@router.post("/batch-test/stop")
async def stop_batch_test(project: Project = Depends(get_project)) -> dict[str, Any]:
    run = await guidance.get_batch(project.id)
    if run and run.get("state") == "running":
        run["state"] = "stopped"
        await guidance.set_batch(project.id, run)
    return {"run": run}
