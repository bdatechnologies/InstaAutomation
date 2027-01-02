"""Numbered citations: [1] after a sentence points at the help page it came from.

Gemini is asked to put the knowledge number after each sentence it took from the knowledge.
Here those numbers are checked against what Gemini was really shown, turned into one number per
help page (1, 2, ... in reading order), and the matching sources are attached to the message.
A reply that cites nothing (a greeting, thanks, small talk) gets no sources at all.
Customers only get numbers that open a page: an uploaded file has none, and its name is private.
"""

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.knowledge import KnowledgeDoc
from app.models.project import Project
from app.services.bot.engine import BotReply
from app.services.help_site import site_settings

MAX_SOURCES = 5
# "[2]" but not a Markdown link "[label](url)"; the space before it goes too when it is removed.
_MARK = re.compile(r"[ \t]?\[(\d{1,2})\](?!\()")
_REPEAT = re.compile(r"(\[(\d{1,2})\])(?:\s?\[\2\])+")  # "[1][1]" -> "[1]"
# "posts [1]." reads better as "posts. [1]", like a footnote.
_BEFORE_STOP = re.compile(r"[ \t]?((?:\[\d{1,2}\][ \t]?)*\[\d{1,2}\])([.,;:!?])")


# "[1, 2]" or "[1,2]" means "[1][2]".
_LIST = re.compile(r"\[(\d{1,2}(?:\s*,\s*\d{1,2})+)\](?!\()")


def _split_lists(text: str) -> str:
    return _LIST.sub(lambda m: "".join(f"[{n.strip()}]" for n in m.group(1).split(",")), text)


def strip_citations(text: str) -> str:
    """Plain text for channels that can't show numbered sources (Instagram, email, tests)."""
    return _MARK.sub("", _split_lists(text)).strip()


async def cite(
    db: AsyncSession, reply: BotReply, *, with_files: bool = False
) -> tuple[str, list[dict[str, Any]]]:
    """The reply text with its numbers renumbered per help page, and those pages as sources.

    with_files also names uploaded files: only for the team's own tests, never for customers.
    """
    if reply.kind != "answer" or not reply.used:
        return strip_citations(reply.text), []
    raw = _split_lists(reply.text)
    if reply.source != "ai":
        page = await db.scalar(
            select(KnowledgeDoc).where(KnowledgeDoc.id == reply.used[0].entry.doc_id)
        )
        if page is None or not await _opens(db, page):  # a typed Q&A or an uploaded file: there is no page to open
            return strip_citations(reply.text), []
        raw = f"{strip_citations(reply.text)} [1]"  # a page's own words
    wanted = [int(n) for n in _MARK.findall(raw)]
    doc_ids = {
        m.entry.doc_id for i, m in enumerate(reply.used, start=1) if i in wanted and m.entry.doc_id
    }
    docs = {
        d.id: d
        for d in (
            await db.scalars(select(KnowledgeDoc).where(KnowledgeDoc.id.in_(doc_ids)))
        ).all()
    } if doc_ids else {}
    urls = {doc_id: await _opens(db, d) for doc_id, d in docs.items()}

    number_of_doc: dict[int, int] = {}
    sources: list[dict[str, Any]] = []

    def renumber(match: re.Match[str]) -> str:
        n = int(match.group(1))
        if not 1 <= n <= len(reply.used):
            return ""
        doc = docs.get(reply.used[n - 1].entry.doc_id or 0)
        # A typed Q&A, an unknown number or (for customers) an uploaded file: nothing to open.
        if doc is None or not (urls[doc.id] or with_files):
            return ""
        if doc.id not in number_of_doc:
            if len(sources) >= MAX_SOURCES:
                return ""
            number_of_doc[doc.id] = len(sources) + 1
            item: dict[str, Any] = {
                "type": "source",
                "n": number_of_doc[doc.id],
                "label": doc.filename,
            }
            if url := urls[doc.id]:
                item["url"] = url
            sources.append(item)
        lead = " " if match.group(0)[0] in " \t" else ""
        return f"{lead}[{number_of_doc[doc.id]}]"

    text = _MARK.sub(renumber, raw)
    text = _REPEAT.sub(r"\1", text)
    text = _BEFORE_STOP.sub(r"\2 \1", text).strip()
    return _once_per_run(text), sources


async def _opens(db: AsyncSession, doc: KnowledgeDoc) -> str:
    """The page to open for this source: none for a help article while the help site is off."""
    url = doc.source_url or ""
    if url.startswith(f"{get_settings().BASE_URL.rstrip('/')}/help/"):
        project = await db.get(Project, doc.project_id)  # as a rule loaded already: no query
        if project is None or not site_settings(project)["enabled"]:
            return ""
    return url


def _once_per_run(text: str) -> str:
    """Several sentences in a row from the same page show its number once, after the last."""
    marks = list(_MARK.finditer(text))
    drop: list[re.Match[str]] = []
    for here, after in zip(marks, marks[1:], strict=False):
        alone = not any(
            other.end() == here.start() or other.start() == here.end()
            for other in marks
            if other is not here
        )
        if alone and here.group(1) == after.group(1) and after.start() != here.end():
            drop.append(here)
    for m in reversed(drop):
        text = text[: m.start()] + text[m.end() :]
    return text
