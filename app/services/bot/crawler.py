"""Lightweight URL & knowledge-file crawler (zero extra RAM, no headless browser)."""

import asyncio
import hashlib
import ipaddress
import logging
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text import storable
from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services.bot.embedder import to_bytes
from app.services.bot.ingest import (
    MAX_CHUNKS_PER_DOC,
    MAX_ITEMS_PER_PROJECT,
    IngestError,
    chunk_text,
    give_up_on_file,
    learn_parts,
    still_there,
)
from app.services.bot.version import bump_knowledge_version, lock_knowledge

logger = logging.getLogger(__name__)

MAX_FETCH_BYTES = 2 * 1024 * 1024  # 2 MB per page/file
MIN_TEXT_CHARS = 60
FETCH_SECONDS = 30  # for a whole page: a site that sends a letter now and then never ends
_TEXT_TYPES = ("text/", "html", "xml", "json", "markdown", "yaml")
_CHARSET = re.compile(rb"""charset\s*=\s*["']?\s*([\w-]+)""", re.I)
_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside"}
_BLOCK_TAGS = {
    "p", "div", "section", "article", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br"
}


class _TextExtractor(HTMLParser):
    """Extract readable body text while skipping scripts, styles, navs, and footers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []
        self._in_title = False
        self._in_h1 = False
        self.title = ""
        self.h1 = ""
        self.links: list[str] = []  # every <a href>, nav menus included

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)
        if t == "title":
            self._in_title = True
        if t == "h1" and not self.h1:
            self._in_h1 = True
        if t in _SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        if t == "h1":
            self._in_h1 = False
        if t in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n\n")
        elif self._skip_depth == 0 and t in ("td", "th"):
            self._parts.append(" ")  # "Gold plan Rs 1499", not "Gold planRs 1499"

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return  # `extract_url_text` adds it, unless the page's own heading says the same
        if self._in_h1:
            self.h1 += data
        if self._skip_depth == 0:
            text = re.sub(r"\s+", " ", data)
            if text.strip():
                self._parts.append(text)

    def text(self) -> str:
        joined = "".join(self._parts)
        return re.sub(r"\n{3,}", "\n\n", joined).strip()


def _blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # is_global is False for private, loopback, link-local (cloud metadata), reserved, etc.
    mapped = getattr(ip, "ipv4_mapped", None)
    return not (mapped or ip).is_global


def validate_public_url(raw: str) -> str:
    """Validate an http(s) URL and block localhost / private-network SSRF targets."""
    url = raw.strip()
    if re.match(r"[\w-]+(\.[\w-]+)*\.[a-z]{2,}(:\d+)?([/?#]|$)", url, re.I):
        url = f"https://{url}"  # typed the way people say it: yoursite.com/help
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise ValueError("Enter a valid http:// or https:// URL.") from exc
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise ValueError("Enter a valid http:// or https:// URL.")
    host = parts.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".localhost", ".internal")):
        raise ValueError("Local or internal URLs can't be crawled from the server.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return url  # a name; checked again after DNS lookup in fetch_url_text
    if _blocked_ip(ip):
        raise ValueError("Private IP addresses can't be crawled.")
    return url


async def _check_resolves_public(url: str) -> None:
    """Reject names that point at internal machines (e.g. "postgres", or DNS to 10.x)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port)
    except (OSError, UnicodeError) as exc:
        raise IngestError(f"There is no website at {host[:80]}. Check the link.") from exc
    for info in infos:
        if _blocked_ip(ipaddress.ip_address(info[4][0])):
            raise IngestError("This URL points to an internal address and can't be crawled.")


MAX_REDIRECTS = 5


def _decode(content_type: str, raw: bytes) -> str:
    """The page as text, also when it's an older one that isn't in UTF-8."""
    raw = raw[:MAX_FETCH_BYTES]
    named = _CHARSET.search(content_type.encode()) or _CHARSET.search(raw[:2048])
    for charset in (named.group(1).decode() if named else "", "utf-8"):
        try:
            if charset:
                return raw.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass
    # The end may have been cut inside a letter; a few wrong bytes are still UTF-8.
    text = raw.decode("utf-8", errors="replace")
    return text if text.count("\ufffd") < 5 + len(text) // 1000 else raw.decode("cp1252", "replace")


def extract_url_text(content_type: str, raw: bytes) -> str:
    """Turn fetched HTTP bytes (plain text, markdown, or HTML) into clean text."""
    decoded = _decode(content_type, raw)
    ct = content_type.lower()
    if "html" in ct or decoded.lstrip().lower().startswith(("<!doctype", "<html")):
        parser = _TextExtractor()
        parser.feed(decoded)
        parser.close()
        title, heading = _clean_title(parser.title), _clean_title(parser.h1)
        said = title in parser.text()[:500] or (heading and heading in title)
        return parser.text() if said else f"{title}\n\n{parser.text()}".strip()
    return decoded.strip()


async def _fetch(url: str) -> tuple[str, str, bytes]:
    """GET a public URL (each redirect re-checked). Returns (final url, content type, body)."""
    try:
        async with asyncio.timeout(FETCH_SECONDS):
            return await _get(url)
    except TimeoutError as exc:
        raise IngestError("This website took too long to answer.") from exc


def _refused(status: int) -> str:
    if status in (401, 403):
        return f"This page needs a sign-in, or doesn't let bots read it (HTTP {status})."
    if status in (404, 410):
        return f"There is no page at this link (HTTP {status})."
    return f"The website answered with an error (HTTP {status}). Try again later."


async def _get(url: str) -> tuple[str, str, bytes]:
    body = b""
    content_type = ""
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=False,  # each hop is checked below
            headers={"User-Agent": "HelpAssistBot/1.0"},
        ) as client:
            for _hop in range(MAX_REDIRECTS + 1):
                try:
                    url = validate_public_url(url)
                except ValueError as exc:
                    raise IngestError(str(exc)) from exc
                await _check_resolves_public(url)
                async with client.stream("GET", url) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        url = str(resp.url.join(resp.headers["location"]))
                        continue
                    if resp.status_code >= 400:
                        raise IngestError(_refused(resp.status_code))
                    content_type = resp.headers.get("content-type", "")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.aiter_bytes():
                        chunks.append(chunk)
                        size += len(chunk)
                        if size >= MAX_FETCH_BYTES:
                            break  # stop downloading huge pages
                    body = b"".join(chunks)
                    break
            else:
                raise IngestError("Too many redirects.")
    except httpx.TimeoutException as exc:
        raise IngestError("This website took too long to answer.") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.info("could not reach %s: %r", url, exc)
        raise IngestError("Couldn't reach this website. Check the link, or try later.") from exc
    return url, content_type, body


def _clean_title(raw: str) -> str:
    return re.sub(r"\s+", " ", storable(raw)).strip()[:200]


async def fetch_page(url: str) -> tuple[str, str]:
    """Fetch `url` and return (clean readable text, page title), or raise IngestError."""
    _final, content_type, body = await _fetch(url)
    kind = content_type.split(";")[0].strip().lower()
    if not any(t in kind for t in _TEXT_TYPES) if kind else b"\x00" in body[:1024]:
        raise IngestError(
            "This link is a file, not a web page. Download it, then upload it here instead."
        )
    text = storable(extract_url_text(content_type, body))
    if len(text.strip()) < MIN_TEXT_CHARS:
        raise IngestError(
            "Couldn't read text from this page (may require login or client-side JS) "
            "— upload a file or paste Q&As instead."
        )
    title = ""
    head = body[:200].decode("utf-8", errors="replace").lstrip().lower()
    if "html" in content_type.lower() or head.startswith(("<!doctype", "<html")):
        parser = _TextExtractor()
        parser.feed(_decode(content_type, body))
        parser.close()
        title = _clean_title(parser.h1) or _clean_title(parser.title)
    return text, title


async def fetch_url_text(url: str) -> str:
    """Fetch `url` and return clean readable text, or raise IngestError."""
    return (await fetch_page(url))[0]


MAX_SITE_PAGES = 100
_NOT_PAGES = re.compile(
    r"\.(png|jpe?g|gif|webp|svg|ico|css|js|json|xml|zip|gz|mp4|mp3|woff2?|ttf|pdf)$", re.I
)


def _page_key(url: str) -> str:
    """A page's address without #anchors, ?queries or a trailing slash."""
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/") or "/", "", ""))


def _under(url: str, start: str) -> bool:
    """Same site, and inside the start page's folder (/docs -> /docs/anything)."""
    u, s = urlsplit(url), urlsplit(start)
    if u.scheme not in ("http", "https") or u.netloc.lower() != s.netloc.lower():
        return False
    base = s.path.rstrip("/")
    return (u.path.rstrip("/") == base or u.path.startswith(base + "/")) and not _NOT_PAGES.search(
        u.path
    )


_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


async def _sitemap_urls(start: str) -> list[str]:
    """Pages listed in the site's sitemap (robots.txt's Sitemap: lines, then /sitemap.xml)."""
    p = urlsplit(start)
    origin = f"{p.scheme}://{p.netloc}"
    maps: list[str] = []
    try:
        _u, _ct, robots = await _fetch(origin + "/robots.txt")
        maps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots.decode("utf-8", "replace"))
    except IngestError:
        pass
    maps = maps or [origin + "/sitemap.xml"]
    pages: list[str] = []
    seen_maps: set[str] = set()
    while maps and len(seen_maps) < 6:  # a sitemap index points at a few more sitemaps
        m = maps.pop(0)
        if m in seen_maps:
            continue
        seen_maps.add(m)
        try:
            _u, _ct, xml = await _fetch(m)
        except IngestError:
            continue
        text = xml.decode("utf-8", "replace")
        locs = _LOC.findall(text)
        if "<sitemapindex" in text.lower():
            maps.extend(locs)
        else:
            pages.extend(locs)
    return pages


async def discover_pages(start: str, limit: int = MAX_SITE_PAGES) -> list[str]:
    """Other pages inside `start`'s folder, so a whole help site can be added at once."""
    start = validate_public_url(start)
    found = await _sitemap_urls(start)
    if not any(_under(u, start) for u in found):
        # No sitemap: use the links on the page itself (docs menus link every article).
        final, content_type, body = await _fetch(start)
        if "html" in content_type.lower():
            parser = _TextExtractor()
            parser.feed(body[:MAX_FETCH_BYTES].decode("utf-8", errors="replace"))
            parser.close()
            found = [urljoin(final, href) for href in parser.links]
    me = _page_key(start)
    pages: list[str] = []
    for url in found:
        key = _page_key(url)
        if _under(key, start) and key != me and key not in pages:
            pages.append(key)
    return sorted(pages)[:limit]


async def sync_url_doc(db: AsyncSession, doc_id: int) -> bool:
    """Fetch, diff-check, chunk, and embed a URL KnowledgeDoc. Returns True if updated."""
    doc = await db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.id == doc_id))
    if doc is None or not doc.source_url:
        return False
    project = await db.scalar(select(Project).where(Project.id == doc.project_id))
    if project is None:
        return False

    now_ms = int(time.time() * 1000)
    try:
        validate_public_url(doc.source_url)
        text, title = await fetch_page(doc.source_url)
        new_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if doc.status == "ready" and doc.content_hash == new_hash:
            await lock_knowledge(db, project)
            if await still_there(db, doc_id) is None:
                await db.commit()
                return False
            if title:
                doc.filename = title[:256]
            doc.last_synced_at_ms = now_ms
            doc.error = None
            await db.commit()
            return False

        chunks = await asyncio.to_thread(chunk_text, text)
        if not chunks:
            raise IngestError("No readable text sections found at this URL.")
        if len(chunks) > MAX_CHUNKS_PER_DOC:
            raise IngestError(
                f"Page is too long ({len(chunks)} sections; limit is {MAX_CHUNKS_PER_DOC})."
            )
        existing_other = int(
            await db.scalar(
                select(func.count())
                .select_from(KnowledgeItem)
                .where(
                    KnowledgeItem.project_id == project.id,
                    (KnowledgeItem.doc_id.is_(None)) | (KnowledgeItem.doc_id != doc.id),
                )
            )
            or 0
        )
        if existing_other + len(chunks) > MAX_ITEMS_PER_PROJECT:
            raise IngestError(
                f"This project would exceed {MAX_ITEMS_PER_PROJECT} knowledge entries."
            )
        vectors = await learn_parts(db, doc_id, chunks)
        if vectors is None:
            return False
    except (IngestError, ValueError) as exc:
        await lock_knowledge(db, project)
        if await still_there(db, doc_id) is None:  # deleted while it was being read
            await db.commit()
            return False
        await give_up_on_file(db, doc, str(exc))
        doc.last_synced_at_ms = now_ms
        await db.commit()
        return False

    await lock_knowledge(db, project)
    if await still_there(db, doc_id) is None:  # deleted while it was being read
        await db.commit()
        return False
    if title:
        doc.filename = title[:256]  # the page's own title names the source in answers
    await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id == doc.id))
    for chunk, vector in zip(chunks, vectors, strict=True):
        db.add(
            KnowledgeItem(
                project_id=project.id,
                kind="chunk",
                doc_id=doc.id,
                text=chunk,
                embedding=to_bytes(vector[None, :]),
                updated_at_ms=now_ms,
            )
        )
    doc.status = "ready"
    doc.chunk_count = len(chunks)
    doc.content_hash = new_hash
    doc.last_synced_at_ms = now_ms
    doc.error = None
    await bump_knowledge_version(db, project)
    await db.commit()
    logger.info("synced %s (%d chunks) for project %d", doc.source_url, len(chunks), project.id)
    return True


async def sync_source(db: AsyncSession, doc_id: int) -> None:
    """Sync one URL source. For a whole site: find its pages now, add new ones, drop removed
    ones, then refresh every page (unchanged pages are skipped by their content hash)."""
    doc = await db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.id == doc_id))
    if doc is None or not doc.source_url:
        return
    if not doc.whole_site:
        await sync_url_doc(db, doc_id)
        return

    await sync_url_doc(db, doc_id)  # the link's own page
    try:
        pages: list[str] | None = await discover_pages(doc.source_url)
    except (IngestError, ValueError) as exc:
        logger.info("could not list pages of %s: %s", doc.source_url, exc)
        pages = None  # keep the pages we already have
    project = await db.scalar(select(Project).where(Project.id == doc.project_id))
    if project is None:
        return
    await lock_knowledge(db, project)
    if await still_there(db, doc_id) is None:  # deleted while its pages were being found
        await db.commit()
        return
    if pages is not None:
        skipped = set(doc.skipped_urls or [])  # as it is now: one may just have been unticked
        pages = [p for p in pages if p not in skipped]
        children = (
            await db.scalars(select(KnowledgeDoc).where(KnowledgeDoc.site_id == doc.id))
        ).all()
        have = {c.source_url: c for c in children}
        wanted = set(pages)
        removed = [c for url, c in have.items() if url not in wanted]
        for child in removed:
            await db.execute(delete(KnowledgeItem).where(KnowledgeItem.doc_id == child.id))
            await db.delete(child)
        now_ms = int(time.time() * 1000)
        for url in pages:
            if url not in have:
                parts = urlsplit(url)
                db.add(
                    KnowledgeDoc(
                        project_id=doc.project_id,
                        site_id=doc.id,
                        filename=f"{parts.netloc}{parts.path}".rstrip("/")[:256],
                        source_url=url,
                        status="processing",
                        created_at_ms=now_ms,
                    )
                )
        if removed:
            await bump_knowledge_version(db, project)
    await db.commit()

    child_ids = (
        await db.scalars(
            select(KnowledgeDoc.id).where(KnowledgeDoc.site_id == doc.id).order_by(KnowledgeDoc.id)
        )
    ).all()
    for child_id in child_ids:
        await sync_url_doc(db, child_id)
