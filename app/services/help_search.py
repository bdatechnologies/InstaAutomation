"""Search on the help site, quick with years of articles.

Reading every article for every search took seconds, and one odd search ten. Instead each article
is read once per published version, and only numbers are kept: which words it has and how often."""

import asyncio
import difflib
import re
import time
from bisect import bisect_left
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from html import unescape

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.help import HelpArticle
from app.services.help_site import Listed

MAX_TERMS = 8  # words of a search that count
KEEP_PROJECTS = 30
READ_AT_ONCE = 50

_WORD = re.compile(r"\w+", re.U)
_STOP = {
    "a", "an", "the", "is", "are", "to", "of", "in", "on", "for", "my", "i", "do", "does",
    "how", "what", "can", "and", "or", "it", "me", "you", "your", "with", "be", "kya", "hai",
    "ka", "ki", "ke", "se", "mein", "kaise",
}  # fmt: skip


def _words(text: str) -> list[str]:
    return [w[:60] for w in _WORD.findall(text.lower()) if len(w) > 1]


def _plain(body_html: str) -> str:
    """The text in one line: enough to show a piece of it, and much quicker to get."""
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", body_html)).split())


@dataclass
class Hit:
    article: Listed
    score: float
    snippet: str


@dataclass
class _Entry:
    version: int  # when it was published
    title: set[int]  # numbers of the words
    description: set[int]
    words: np.ndarray  # numbers of the words in its text, and how often each comes
    counts: np.ndarray


Postings = dict[int, list[int]]  # the number of a word: the places of the articles that have it


@dataclass
class _Snapshot:
    """Everything a search needs, never changed again: many search while new ones are read."""

    place: dict[int, int]  # article id: its place in the rows below
    known: list[str]  # all words, sorted, and the number of each
    number: list[int]
    starts: np.ndarray  # word number: where its part of the two rows below begins
    owner: np.ndarray  # the place of an article that has it ...
    count: np.ndarray  # ... and how often
    title: Postings
    description: Postings
    corrected: dict[str, list[str]] = field(default_factory=dict)

    def starting(self, term: str) -> range:
        """The words that begin with this one (itself first, if it's a word)."""
        first = bisect_left(self.known, term)
        return range(first, bisect_left(self.known, term + "\U0010ffff", first))

    def times(self, numbers: list[int]) -> np.ndarray:
        """How often any of these words comes, per article."""
        out = np.zeros(len(self.place))
        for number in numbers:
            part = slice(self.starts[number], self.starts[number + 1])
            out[self.owner[part]] += self.count[part]
        return out

    def having(self, numbers: list[int], postings: Postings) -> np.ndarray:
        out = np.zeros(len(self.place), bool)
        for number in numbers:
            out[postings.get(number, [])] = True
        return out

    def close(self, term: str) -> list[str]:
        """Words like a misspelt one. Only those about as long that begin alike are compared:
        comparing with every word there is held the server up."""
        if term not in self.corrected:
            likely = [
                w
                for w in self.known
                if abs(len(w) - len(term)) <= 2 and (w[0] == term[0] or w[1:2] == term[1:2])
            ]
            if len(self.corrected) > 1000:
                self.corrected.clear()
            self.corrected[term] = difflib.get_close_matches(term, likely, n=2, cutoff=0.78)
        return self.corrected[term]


class SearchIndex:
    def __init__(self) -> None:
        self.entries: dict[int, _Entry] = {}
        self.numbers: dict[str, int] = {}
        self._made: _Snapshot | None = None
        self.last: _Snapshot | None = None  # still good enough while new articles are read
        self.rest_until = 0.0

    def add(self, a: Listed, body_html: str) -> None:
        title, about = _words(a.published_title or ""), _words(a.published_description or "")
        counts = Counter(_words(_plain(body_html)))
        for word in (*title, *about, *counts):
            self.numbers.setdefault(word, len(self.numbers))
        self.entries[a.id] = _Entry(
            a.published_at_ms or 0,
            {self.numbers[w] for w in title},
            {self.numbers[w] for w in about},
            np.fromiter((self.numbers[w] for w in counts), np.uint32, len(counts)),
            np.fromiter(counts.values(), np.uint32, len(counts)),
        )
        self._made = None

    def stale(self, articles: list[Listed]) -> list[Listed]:
        """Articles published since they were last read."""
        old = self.entries
        return [a for a in articles if a.id not in old or old[a.id].version != a.published_at_ms]

    def keep_only(self, ids: set[int]) -> None:
        for gone in self.entries.keys() - ids:
            del self.entries[gone]
            self._made = None

    def snapshot(self) -> _Snapshot:
        if self._made is None:
            entries = list(self.entries.values())
            title: Postings = {}
            about: Postings = {}
            for n, e in enumerate(entries):
                for number in e.title:
                    title.setdefault(number, []).append(n)
                for number in e.description:
                    about.setdefault(number, []).append(n)
            empty = np.zeros(0, np.uint32)
            words = np.concatenate([empty, *(e.words for e in entries)])
            counts = np.concatenate([empty, *(e.counts for e in entries)])
            owner = np.repeat(np.arange(len(entries)), [len(e.words) for e in entries])
            by_word = np.argsort(words, kind="stable")
            known = sorted(self.numbers)
            self._made = _Snapshot(
                place={article_id: n for n, article_id in enumerate(self.entries)},
                known=known,
                number=[self.numbers[w] for w in known],
                starts=np.searchsorted(words[by_word], np.arange(len(known) + 1)),
                owner=owner[by_word],
                count=counts[by_word],
                title=title,
                description=about,
            )
            self.last = self._made
        return self._made


def find(
    index: _Snapshot, articles: list[Listed], query: str, limit: int = 10
) -> tuple[list[tuple[Listed, float]], list[str]]:
    """The best of these articles with their scores, and the words that matched. Title words
    count most; small typos still match."""
    words = _words(query)
    terms = list(dict.fromkeys([w for w in words if w not in _STOP] or words))[:MAX_TERMS]
    articles = [a for a in articles if a.id in index.place]
    if not terms or not articles:
        return [], []
    where = np.array([index.place[a.id] for a in articles])
    scores, matched = np.zeros(len(articles)), np.zeros(len(articles))
    looked_for: list[str] = []
    for term in terms:
        begin = index.starting(term)
        spelt = bool(begin) and (len(term) >= 3 or index.known[begin[0]] == term)
        best = np.zeros(len(articles))
        for word in [term] if spelt else index.close(term):
            looked_for.append(word)
            begin = index.starting(word)
            itself = [index.number[begin[0]]] if begin and index.known[begin[0]] == word else []
            longer = [index.number[n] for n in begin] if len(word) >= 3 else itself
            exact = index.times(itself)
            times = np.where(exact > 0, exact, index.times(longer))
            title = np.where(
                index.having(itself, index.title), 6, 4 * index.having(longer, index.title)
            )
            about = 3 * index.having(itself, index.description)
            score = (np.minimum(times, 5) * 0.8 + title + about)[where]
            best = np.maximum(best, score * (1.0 if word == term else 0.7))
        scores += best
        matched += best > 0
    scores *= matched / len(terms)  # articles matching every word rank first
    phrase = " ".join(words)
    if len(phrase) > 3:
        for n in np.flatnonzero(matched):
            if phrase in (articles[n].published_title or "").lower():
                scores[n] += 8
    # (Equal ones stay in the order of the list.)
    order = [n for n in np.argsort(-scores, kind="stable")[:limit] if matched[n]]
    return [(articles[n], float(scores[n])) for n in order], looked_for


def snippet(text: str, terms: list[str], width: int = 160) -> str:
    """The part of the text around the first word that matched."""
    low = text.lower()
    pos = min((p for t in terms if (p := low.find(t)) >= 0), default=-1)
    if pos < 0:
        return text[:width].rstrip() + ("…" if len(text) > width else "")
    start = max(0, pos - 50)
    piece = text[start : start + width].strip()
    return ("…" if start else "") + piece + ("…" if start + width < len(text) else "")


_indexes: OrderedDict[int, SearchIndex] = OrderedDict()
_locks: dict[int, asyncio.Lock] = {}


async def _bodies(db: AsyncSession, ids: list[int]) -> dict[int, str]:
    rows = await db.execute(
        select(HelpArticle.id, HelpArticle.published_body_html).where(HelpArticle.id.in_(ids))
    )
    return {i: body or "" for i, body in rows.all()}


async def search(
    db: AsyncSession, project_id: int, articles: list[Listed], query: str, limit: int = 10
) -> list[Hit]:
    """Rank these published articles (all that this reader may see) for a query."""
    if not _words(query) or not articles:
        return []
    index = _indexes.setdefault(project_id, SearchIndex())
    _indexes.move_to_end(project_id)
    while len(_indexes) > KEEP_PROJECTS:
        _indexes.popitem(last=False)
    await db.commit()  # nothing to save: others can use the connection while this one thinks
    lock = _locks.setdefault(project_id, asyncio.Lock())
    resting = lock.locked() or time.monotonic() < index.rest_until
    if index.last is not None and resting:
        made = index.last  # the newest ones are being read: they are found a moment later
    elif index.stale(articles):
        async with lock:  # read by one, not by all
            # Readers who may see fewer articles must not make the others be read again.
            if len(index.entries) > len(articles) + 500:
                index.keep_only({a.id for a in articles})
            new = index.stale(articles)
            for start in range(0, len(new), READ_AT_ONCE):
                some = new[start : start + READ_AT_ONCE]
                bodies = await _bodies(db, [a.id for a in some])

                def read(some: list[Listed] = some, bodies: dict[int, str] = bodies) -> None:
                    for a in some:
                        index.add(a, bodies.get(a.id, ""))

                await db.commit()
                await asyncio.to_thread(read)
            began = time.monotonic()
            made = await asyncio.to_thread(index.snapshot)
            # With thousands of articles this takes a while: not again for every one published.
            index.rest_until = time.monotonic() + 10 * (time.monotonic() - began)
    else:
        made = index.snapshot()
    found, words = await asyncio.to_thread(find, made, articles, query, limit)
    bodies = await _bodies(db, [a.id for a, _ in found])
    return [Hit(a, s, snippet(_plain(bodies.get(a.id, "")), words)) for a, s in found]
