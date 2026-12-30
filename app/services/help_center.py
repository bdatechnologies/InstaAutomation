"""Help Center helpers: safe article HTML, slugs, public links, and the chatbot's copy.

Articles are written in a rich editor that produces HTML. Every save is cleaned here with an
allow-list, so the public site can show it as-is without risking scripts or tracking pixels.
Publishing an article also gives the chatbot a knowledge document whose source link is the
article's public page, so bot answers cite it like any crawled page.
"""

import asyncio
import hashlib
import logging
import re
import secrets
import time
import unicodedata
from html.parser import HTMLParser
from typing import Any

import nh3
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.config import get_settings
from app.models.help import HelpArticle, HelpArticleVersion, HelpCollection
from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services.bot.version import bump_knowledge_version, lock_knowledge

logger = logging.getLogger(__name__)

MAX_BODY_CHARS = 200_000
MAX_VERSIONS_KEPT = 30

_TAGS = {
    "p", "br", "hr", "h2", "h3", "h4", "strong", "b", "em", "i", "u", "s", "code", "pre",
    "blockquote", "ul", "ol", "li", "a", "img", "figure", "figcaption", "table", "thead",
    "tbody", "tr", "th", "td", "div", "span", "mark", "iframe", "details", "summary",
}
_ATTRS = {
    "a": {"href", "title", "target"},
    "img": {"src", "alt", "title", "width", "height"},
    "iframe": {"src", "width", "height", "allowfullscreen"},
    "div": {"data-callout"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
    "ol": {"start"},
    "code": {"class"},
    "pre": {"class"},
    "h2": {"id"},
    "h3": {"id"},
}
# Only these sites can be embedded as videos.
_VIDEO_SRC = re.compile(
    r"^https://(www\.youtube(-nocookie)?\.com/embed/|player\.vimeo\.com/video/|www\.loom\.com/embed/)"
)
CALLOUTS = {"info", "tip", "warning"}


def _attr_filter(tag: str, attr: str, value: str) -> str | None:
    if tag == "iframe" and attr == "src":
        return value if _VIDEO_SRC.match(value) else None
    if tag == "img" and attr == "src":
        return value if value.startswith("https://") else None
    if tag == "div" and attr == "data-callout":
        return value if value in CALLOUTS else None
    if tag == "a" and attr == "target":
        return "_blank" if value == "_blank" else None
    if attr == "class":
        return value if re.fullmatch(r"language-[a-z0-9+#-]{1,20}", value) else None
    return value


def clean_html(html: str) -> str:
    """Keep only formatting the help site supports; drops scripts, styles and event handlers."""
    cleaned = nh3.clean(
        html[:MAX_BODY_CHARS],
        tags=_TAGS,
        attributes=_ATTRS,
        url_schemes={"https", "http", "mailto", "tel"},
        attribute_filter=_attr_filter,
        link_rel="noopener noreferrer",
    )
    # An iframe whose src was refused would otherwise stay as an empty box.
    cleaned = re.sub(r"<iframe(?![^>]*\ssrc=)[^>]*>\s*</iframe>", "", cleaned)
    return re.sub(r"<img(?![^>]*\ssrc=)[^>]*>", "", cleaned)


def has_content(html: str) -> bool:
    """Something to read or look at: a picture or a video alone is an article too."""
    return bool(re.search(r"<(?:img|iframe)\s", html) or html_to_text(html))


def revision(article: HelpArticle) -> str:
    """Changes whenever the words change, so an older screen can't overwrite a newer text."""
    parts = "\0".join((article.title, article.description, article.body_html))
    return hashlib.sha256(parts.encode()).hexdigest()[:16]


class _TextOnly(HTMLParser):
    _BLOCK = {"p", "h2", "h3", "h4", "li", "tr", "blockquote", "pre", "div", "figcaption", "br"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._BLOCK:
            self.parts.append("\n\n" if tag != "li" else "\n- ")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(html: str) -> str:
    """Readable plain text, with paragraphs kept apart (for the bot and search)."""
    parser = _TextOnly()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def slugify(text: str, fallback: str = "article") -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:80].strip("-")
    return slug or fallback


def now_ms() -> int:
    return int(time.time() * 1000)


async def unique_slug(
    db: AsyncSession, model: type[HelpArticle] | type[HelpCollection], project_id: int,
    wanted: str, own_id: int | None = None,
) -> str:
    base, n = wanted, 2
    while True:
        stmt = select(model.id).where(model.project_id == project_id, model.slug == wanted)
        if own_id is not None:
            stmt = stmt.where(model.id != own_id)
        if await db.scalar(stmt) is None:
            return wanted
        wanted, n = f"{base}-{n}", n + 1


async def ensure_help_slug(db: AsyncSession, project: Project) -> str:
    """The project's public help address part, e.g. "acme" in /help/acme."""
    if project.help_slug:
        return project.help_slug
    base = slugify(project.name, "help")[:40]
    wanted = base
    while await db.scalar(select(Project.id).where(Project.help_slug == wanted)) is not None:
        wanted = f"{base}-{secrets.token_hex(2)}"
    project.help_slug = wanted
    return wanted


def help_home_url(project: Project) -> str:
    return f"{get_settings().BASE_URL.rstrip('/')}/help/{project.help_slug}"


def article_url(project: Project, article: HelpArticle) -> str:
    return f"{help_home_url(project)}/articles/{article.id}-{article.slug}"


def audience(article: HelpArticle) -> str:
    """Who can read it: everyone, signed_in (customers the website verified) or team."""
    if article.internal:
        return "team"
    return "signed_in" if article.signed_in_only else "everyone"


def is_published(article: HelpArticle) -> bool:
    return article.published_body_html is not None


def has_unpublished_changes(article: HelpArticle) -> bool:
    return is_published(article) and (
        article.title != article.published_title
        or article.description != (article.published_description or "")
        or article.body_html != article.published_body_html
    )


async def publish(db: AsyncSession, project: Project, article: HelpArticle, author: str) -> None:
    """Make the working copy live and keep a snapshot of it (the bot is updated afterwards)."""
    await ensure_help_slug(db, project)
    at = now_ms()
    article.published_title = article.title
    article.published_description = article.description
    article.published_body_html = article.body_html
    article.published_at_ms = at
    article.updated_at_ms = at
    db.add(
        HelpArticleVersion(
            article_id=article.id,
            title=article.title,
            description=article.description,
            body_html=article.body_html,
            author=author,
            created_at_ms=at,
        )
    )
    await db.flush()
    # Keep the newest snapshots only.
    old = (
        await db.scalars(
            select(HelpArticleVersion.id)
            .where(HelpArticleVersion.article_id == article.id)
            .order_by(HelpArticleVersion.id.desc())
            .offset(MAX_VERSIONS_KEPT)
        )
    ).all()
    if old:
        await db.execute(delete(HelpArticleVersion).where(HelpArticleVersion.id.in_(old)))


async def drop_from_bot(db: AsyncSession, project: Project, article: HelpArticle) -> None:
    """Remove the chatbot's copy (on unpublish or delete)."""
    if article.knowledge_doc_id is not None:
        await db.execute(delete(KnowledgeDoc).where(KnowledgeDoc.id == article.knowledge_doc_id))
        article.knowledge_doc_id = None
        await bump_knowledge_version(db, project)


async def hold(db: AsyncSession, project: Project, readers_see_it: bool = True) -> None:
    """One change to this project's Help Center at a time, until the commit. Two people making
    "Refunds" at once, or a collection deleted while someone writes in it, ended in an error."""
    await lock_knowledge(db, project)
    if readers_see_it:
        project.help_version += 1  # nobody else can change it: we hold the project


async def _reread(db: AsyncSession, article_id: int) -> HelpArticle | None:
    """The article as it is now, held until the commit. (Hold the project first.)"""
    return await db.scalar(
        select(HelpArticle)
        .where(HelpArticle.id == article_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def sync_article_to_bot(db: AsyncSession, article_id: int) -> bool:
    """Worker job: (re)build the chatbot's knowledge from the article's published text. False if
    there was nothing to learn, or it was changed meanwhile and must be read again."""
    from app.services.bot.embedder import get_embedder, to_bytes
    from app.services.bot.ingest import LEARN_AT_ONCE, MAX_CHUNKS_PER_DOC, chunk_text

    article = await db.scalar(select(HelpArticle).where(HelpArticle.id == article_id))
    if article is None or not is_published(article):
        return False
    published_at = article.published_at_ms
    title = article.published_title or "Article"
    about, html = article.published_description or "", article.published_body_html or ""
    await db.commit()  # learning takes a while: hold nothing meanwhile

    def cut_up() -> list[str]:
        return chunk_text(f"{title}\n\n{about}\n\n{html_to_text(html)}".strip())

    chunks = (await asyncio.to_thread(cut_up))[:MAX_CHUNKS_PER_DOC]
    if not chunks:
        return False
    vectors: list[Any] = []
    for start in range(0, len(chunks), LEARN_AT_ONCE):
        part = chunks[start : start + LEARN_AT_ONCE]
        vectors.extend(await asyncio.to_thread(get_embedder().embed, part, "passage"))

    project = await db.get(Project, article.project_id)
    if project is None:
        return False
    await lock_knowledge(db, project)
    article = await _reread(db, article_id)
    # Taken offline, deleted or published again while it was being learned: this text is old.
    if article is None or not is_published(article) or article.published_at_ms != published_at:
        await db.commit()
        return False
    doc = None
    if article.knowledge_doc_id is not None:
        doc = await db.scalar(
            select(KnowledgeDoc).where(KnowledgeDoc.id == article.knowledge_doc_id)
        )
    at = now_ms()
    if doc is None:
        doc = KnowledgeDoc(project_id=project.id, filename=title[:256], created_at_ms=at)
        db.add(doc)
        await db.flush()
        article.knowledge_doc_id = doc.id
    doc.filename = title[:256]
    _doc_audience(project, article, doc)
    doc.status, doc.error, doc.content = "ready", None, None
    doc.chunk_count = len(chunks)
    doc.last_synced_at_ms = max(at, published_at or 0)
    await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id == doc.id))
    for chunk, vector in zip(chunks, vectors, strict=True):
        db.add(
            KnowledgeItem(
                project_id=project.id,
                kind="chunk",
                doc_id=doc.id,
                text=chunk,
                embedding=to_bytes(vector[None, :]),
                updated_at_ms=at,
            )
        )
    await bump_knowledge_version(db, project)
    await db.commit()
    logger.info("help article %d synced to the bot (%d chunks)", article_id, len(chunks))
    return True


async def articles_to_learn(db: AsyncSession, limit: int = 20) -> list[int]:
    """Published articles the bot doesn't know yet, or knows an older version of."""
    rows = await db.scalars(
        select(HelpArticle.id)
        .outerjoin(KnowledgeDoc, KnowledgeDoc.id == HelpArticle.knowledge_doc_id)
        .where(
            HelpArticle.published_at_ms.is_not(None),
            or_(
                KnowledgeDoc.id.is_(None),
                KnowledgeDoc.last_synced_at_ms.is_(None),
                KnowledgeDoc.last_synced_at_ms < HelpArticle.published_at_ms,
            ),
        )
        .order_by(HelpArticle.published_at_ms.desc(), HelpArticle.id.desc())  # newest first
        .limit(limit)
    )
    return list(rows.all())


async def move_links(db: AsyncSession, project: Project) -> None:
    """The help site has a new address: the bot's links follow, without learning it all again."""
    rows = await db.execute(
        select(HelpArticle, KnowledgeDoc)
        .join(KnowledgeDoc, KnowledgeDoc.id == HelpArticle.knowledge_doc_id)
        .where(HelpArticle.project_id == project.id)
        .options(defer(HelpArticle.body_html), defer(HelpArticle.published_body_html))
    )
    for article, doc in rows.all():
        _doc_audience(project, article, doc)
    await bump_knowledge_version(db, project)


async def set_doc_internal(db: AsyncSession, project: Project, article: HelpArticle) -> None:
    """Hide (or show) the article's knowledge from the customer chatbot right away.

    The worker's full re-sync follows; this makes the change safe before it runs.
    """
    doc = await db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.id == article.knowledge_doc_id))
    if doc is not None:
        _doc_audience(project, article, doc)
        await bump_knowledge_version(db, project)


def _doc_audience(project: Project, article: HelpArticle, doc: KnowledgeDoc) -> None:
    # Internal articles: team tools only. Signed-in ones: verified customers only. Neither
    # gets a link in answers, as their help site page is not open to everyone.
    doc.internal = article.internal
    doc.signed_in_only = article.signed_in_only and not article.internal
    hidden = article.internal or article.signed_in_only
    doc.source_url = None if hidden else article_url(project, article)


def epoch_day(at_ms: int) -> int:
    return at_ms // 86_400_000


async def record_view(db: AsyncSession, project_id: int, article_id: int, at_ms: int) -> None:
    """Add one view to the article's count for today (caller commits)."""
    from app.models.help import HelpArticleView

    day = epoch_day(at_ms)
    updated = await db.execute(
        update(HelpArticleView)
        .where(HelpArticleView.article_id == article_id, HelpArticleView.day == day)
        .values(views=HelpArticleView.views + 1)
    )
    if getattr(updated, "rowcount", 0):
        return
    # First view today. Two can arrive at once: if the other one made the row first,
    # add to it instead of failing.
    try:
        async with db.begin_nested():
            db.add(HelpArticleView(project_id=project_id, article_id=article_id, day=day, views=1))
    except IntegrityError:
        await db.execute(
            update(HelpArticleView)
            .where(HelpArticleView.article_id == article_id, HelpArticleView.day == day)
            .values(views=HelpArticleView.views + 1)
        )


async def help_doc_ids(db: AsyncSession) -> set[int]:
    """Knowledge docs owned by help articles (the daily URL re-crawl must skip them)."""
    rows = await db.scalars(
        select(HelpArticle.knowledge_doc_id).where(HelpArticle.knowledge_doc_id.is_not(None))
    )
    return {int(r) for r in rows.all() if r is not None}


async def article_counts(db: AsyncSession, project_id: int) -> dict[int | None, int]:
    rows = await db.execute(
        select(HelpArticle.collection_id, func.count())
        .where(HelpArticle.project_id == project_id)
        .group_by(HelpArticle.collection_id)
    )
    return {cid: int(n) for cid, n in rows.all()}
