"""Per-project in-memory search index over embedded knowledge items.

Each project's vectors are loaded from Postgres once and cached; any change to the project's
knowledge bumps `project.knowledge_version`, which makes the next search reload them.
"""

import asyncio
import math
import re
from array import array
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.models.project import Project
from app.services.bot.embedder import DIM, from_bytes, get_embedder

if TYPE_CHECKING:
    from app.services.bot.passages import Passage
    from app.services.bot.stored import Vocabulary


@dataclass(frozen=True)
class Entry:
    item_id: int
    kind: str  # qa | chunk
    question: str | None
    answer: str  # the Q&A answer, or the chunk text
    doc_id: int | None = None
    from_answer: bool = False  # matched the Q&A's answer text rather than one of its phrasings
    internal: bool = False  # from an internal (team-only) article: never shown to customers
    signed_in: bool = False  # from a signed-in-only article: verified customers only
    wordings: tuple[str, ...] = ()  # a Q&A's other ways to ask it


@dataclass(frozen=True)
class Match:
    entry: Entry
    score: float


@dataclass
class ProjectIndex:
    version: int
    vectors: np.ndarray  # (n, DIM), one row per phrasing or chunk
    entries: list[Entry]  # parallel to vectors
    words: "WordIndex | None" = None  # built the first time it's needed
    # For answers without AI (see stored.py), also built when first needed.
    vocabulary: "Vocabulary | None" = None
    parts: "dict[int, tuple[list[Passage], np.ndarray]]" = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.entries


_cache: dict[int, ProjectIndex] = {}


async def get_index(db: AsyncSession, project: Project) -> ProjectIndex:
    cached = _cache.get(project.id)
    if cached is not None and cached.version == project.knowledge_version:
        return cached

    items = (
        await db.scalars(
            select(KnowledgeItem).where(
                KnowledgeItem.project_id == project.id, KnowledgeItem.embedding.is_not(None)
            )
        )
    ).all()
    flags = (
        await db.execute(
            select(KnowledgeDoc.id, KnowledgeDoc.internal, KnowledgeDoc.signed_in_only).where(
                KnowledgeDoc.project_id == project.id,
                KnowledgeDoc.internal.is_(True) | KnowledgeDoc.signed_in_only.is_(True),
            )
        )
    ).all()
    internal_docs = {int(i) for i, internal, _s in flags if internal}
    signed_in_docs = {int(i) for i, _internal, signed in flags if signed}
    blocks: list[np.ndarray] = []
    entries: list[Entry] = []
    for item in items:
        assert item.embedding is not None
        vectors = from_bytes(item.embedding)
        entry = Entry(
            item_id=item.id,
            kind=item.kind,
            question=item.question,
            answer=(item.answer if item.kind == "qa" else item.text) or "",
            doc_id=item.doc_id,
            internal=item.doc_id in internal_docs or item.audience == "team",
            signed_in=item.doc_id in signed_in_docs or item.audience == "signed_in",
            wordings=tuple(item.alt_questions or ()),
        )
        blocks.append(vectors)
        if item.kind == "qa" and len(vectors) > 1:
            entries.extend([entry] * (len(vectors) - 1))
            entries.append(replace(entry, from_answer=True))
        else:
            entries.extend([entry] * len(vectors))
    matrix = np.vstack(blocks) if blocks else np.zeros((0, DIM), dtype=np.float32)
    index = ProjectIndex(version=project.knowledge_version, vectors=matrix, entries=entries)
    _cache[project.id] = index
    return index


def search(
    index: ProjectIndex,
    query_vector: np.ndarray,
    k: int = 5,
    include_internal: bool = False,
    include_signed_in: bool = False,
) -> list[Match]:
    """Best matches for a query vector, highest first.

    Internal (team-only) knowledge is left out unless `include_internal` (team tools only).
    Signed-in-only knowledge is left out unless `include_signed_in` (a verified customer, or
    team tools, which include it too).

    A Q&A can appear twice: once for its best phrasing, once for its answer text.
    """
    if index.empty:
        return []
    scores = index.vectors @ query_vector
    best: dict[tuple[int, bool], Match] = {}
    for row in np.argsort(-scores):
        entry = index.entries[int(row)]
        if entry.internal and not include_internal:
            continue
        if entry.signed_in and not (include_signed_in or include_internal):
            continue
        key = (entry.item_id, entry.from_answer)
        if key not in best:
            best[key] = Match(entry=entry, score=float(scores[row]))
            if len(best) == k:
                break
    return list(best.values())


_WORD_RE = re.compile(r"[\w\u0900-\u0dff]+")  # Indic vowel signs aren't \w, but belong to the word
LINE_WORDS = 60
# A line sharing less than this of the question's letters is about something else.
MIN_WORD_SCORE = 0.3


def _letter_groups(text: str) -> set[str]:
    """Every three letters in a row of each word of four or more letters. A misspelled word still
    shares most of them ("cancle" and "cancelled")."""
    groups: set[str] = set()
    for word in _WORD_RE.findall(text.lower()):
        if len(word) > 3:
            padded = f" {word} "
            groups.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return groups


def _lines(entry: Entry) -> list[str]:
    lines: list[str] = [entry.question or ""]
    for line in entry.answer.splitlines():
        words = line.split()
        lines += [" ".join(words[i : i + LINE_WORDS]) for i in range(0, len(words), LINE_WORDS)]
    return [line for line in lines if line]


class WordIndex:
    """Finds knowledge by the words in it, one line at a time.

    The vectors describe a whole section, so a single fact inside a long one ("if a payment
    fails, access stays for 7 days") can be missed by them. Its own line has the customer's words.
    """

    def __init__(self, entries: list[Entry]) -> None:
        self.items = list({e.item_id: replace(e, from_answer=False) for e in entries}.values())
        found_in: dict[str, array[int]] = {}
        item_of_line: list[int] = []
        in_items: Counter[str] = Counter()
        for number, entry in enumerate(self.items):
            whole: set[str] = set()
            for line in _lines(entry):
                groups = _letter_groups(line)
                for group in groups:
                    found_in.setdefault(group, array("i")).append(len(item_of_line))
                item_of_line.append(number)
                whole |= groups
            in_items.update(whole)
        self._found_in = found_in
        self._item_of_line = np.array(item_of_line, dtype=np.int32)
        self._in_items = in_items

    def _weight(self, group: str) -> float:
        return math.log(1 + len(self.items) / (1 + self._in_items[group]))  # rare words count most

    def best(self, text: str) -> list[tuple[Entry, float]]:
        """Items with a line like `text`, best first, with the share of its letters found."""
        groups = _letter_groups(text)
        if not groups or not len(self._item_of_line):
            return []
        line_scores = np.zeros(len(self._item_of_line))
        for group in groups:
            lines = self._found_in.get(group)
            if lines is not None:
                line_scores[np.frombuffer(lines, dtype=np.int32)] += self._weight(group)
        scores = np.zeros(len(self.items))
        np.maximum.at(scores, self._item_of_line, line_scores)
        scores /= sum(self._weight(g) for g in groups)
        order = np.argsort(-scores, kind="stable")
        return [(self.items[i], float(scores[i])) for i in order if scores[i] >= MIN_WORD_SCORE]


async def search_words(
    index: ProjectIndex,
    text: str,
    query_vector: np.ndarray,
    k: int = 3,
    include_signed_in: bool = False,
) -> list[Match]:
    """The `k` items whose own words are most like the message's. Never team-only knowledge.

    The score of each is the usual one (from the vectors), so thresholds mean the same."""
    if index.empty:
        return []
    if index.words is None:
        index.words = await asyncio.to_thread(WordIndex, index.entries)
    scores = index.vectors @ query_vector
    found: list[Match] = []
    for entry, _share in index.words.best(text):
        if entry.internal or (entry.signed_in and not include_signed_in):
            continue
        score = max(
            float(scores[row]) for row, e in enumerate(index.entries) if e.item_id == entry.item_id
        )
        found.append(Match(entry=entry, score=score))
        if len(found) == k:
            break
    return found


async def embed_query(text: str) -> np.ndarray:
    vectors: np.ndarray = await asyncio.to_thread(get_embedder().embed, [text], "query")
    row: np.ndarray = vectors[0]
    return row


def clear_cache() -> None:
    _cache.clear()
