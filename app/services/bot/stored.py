"""Answer from the knowledge itself, word for word, without any AI: only when it surely fits.

The search model finds the nearest knowledge, but it is always near something: "add TikTok pixel"
is 84% like "add Facebook pixel". So the customer's own words must be in the knowledge too, and a
word that is nowhere in it ("tiktok", "refund", "yearly") means it isn't covered. When in doubt
there is no answer here, and the team gets the chat.
"""

import asyncio
import math
import re
from dataclasses import dataclass, replace

import numpy as np

from app.services.bot.embedder import get_embedder
from app.services.bot.knowledge import Entry, Match, ProjectIndex
from app.services.bot.passages import Passage, passages, topic_answer
from app.services.bot.wording import (
    _words,
    asked_about,
    has_other_number,
    misses_the_count,
    same_word,
)

MIN_FOUND = 0.8  # how much of what they ask about must be in the piece of knowledge...
MIN_FOUND_TOGETHER = 0.5  # ...and in the very part that is sent
SAME_QUESTION = 0.12  # above the threshold: their question is one the knowledge lists
CLOSE = 0.02  # above the threshold: near enough when the words are there
CLOSE_ONE_WORD = 0.05  # one word says less, so the rest must be closer
WORD_BONUS = 0.1
TITLE_BONUS = 0.08  # "Connect Pipedrive" is more about Pipedrive than a page that names it
CLOSER_ELSEWHERE = 0.02  # another part this much nearer, without their words: not certain
MAX_TRIED = 4
MAX_ADDED = 2  # more parts sent when they ask about several things at once
MAX_KEPT = 400  # pieces of knowledge whose parts stay ready in memory, per project

# "gold and silver", "gold aur silver", "gold, silver": more than one thing is asked.
_SEVERAL = re.compile(r"\b(and|or|aur|also|plus|vs)\b|[,&/+]|\?.*\w", re.I)


@dataclass(frozen=True)
class Stored:
    match: Match
    text: str
    sure: bool  # the customer asked one of the questions the knowledge lists


class Vocabulary:
    """Which words are in which piece of knowledge."""

    def __init__(self, entries: list[Entry]) -> None:
        self.words: dict[int, set[str]] = {}
        self._where: dict[str, set[int]] = {}
        for entry in entries:
            if entry.item_id not in self.words:
                known = "\n".join([entry.question or "", *entry.wordings, entry.answer])
                self.words[entry.item_id] = set(_words(known))
        for item, words in self.words.items():
            for word in words:
                self._where.setdefault(word, set()).add(item)

    def weigh(self, word: str) -> tuple[float, set[int]]:
        """How telling a word is (rare ones most), and the items with it in any form."""
        items: set[int] = set()
        for known, where in self._where.items():
            if same_word(word, known):
                items |= where
        return math.log(1 + len(self.words) / (1 + len(items))) + 0.1, items


def _share(weights: dict[str, float], words: set[str]) -> float:
    total = sum(weights.values())
    if not total:
        return 0.0
    found = sum(v for w, v in weights.items() if any(same_word(w, k) for k in words))
    return found / total


def _parts(entry: Entry) -> list[Passage]:
    if entry.kind == "qa":
        return [Passage(q, entry.answer) for q in (entry.question or "", *entry.wordings) if q]
    return passages(entry.answer)


async def _embedded_parts(index: ProjectIndex, entry: Entry) -> tuple[list[Passage], np.ndarray]:
    kept = index.parts.get(entry.item_id)
    if kept is None:
        parts = _parts(entry)
        vectors = (
            await asyncio.to_thread(get_embedder().embed, [p.text for p in parts], "passage")
            if parts
            else np.zeros((0, 1), dtype=np.float32)
        )
        if len(index.parts) >= MAX_KEPT:
            index.parts.pop(next(iter(index.parts)))
        kept = index.parts[entry.item_id] = (parts, vectors)
    return kept


def _rest_of_answer(
    asked: list[str], reply: Passage, parts: list[Passage], nearness: list[float]
) -> list[str]:
    """The other parts they asked about too: "gold and silver price" needs both lines."""
    have = set(_words(f"{reply.text} {reply.reply}"))
    missing = [w for w in asked if not any(same_word(w, k) for k in have)]
    rest: list[str] = []
    for n in sorted(range(len(parts)), key=lambda i: -nearness[i]):
        words = set(_words(f"{parts[n].text} {parts[n].reply}"))
        new = [w for w in missing if any(same_word(w, k) for k in words)]
        if new and parts[n].reply != reply.reply and parts[n].reply not in rest:
            rest.append(parts[n].reply)
            missing = [w for w in missing if w not in new]
    return rest


def _detail_they_need(asked: list[str], reply: Passage, parts: list[Passage]) -> str:
    """A topic's answer can be a general one, with the point in a detail below it: "how do I
    publish" needs "Use the Publish button", not only what the editor is for."""
    have = set(_words(reply.reply))
    missing = [w for w in asked if not any(same_word(w, k) for k in have)]
    best, most = "", 0
    for part in parts:
        if part.text != part.reply or part.reply in reply.reply:
            continue  # only the details, which are sent as they are written
        found = sum(any(same_word(w, k) for k in _words(part.reply)) for w in missing)
        if found > most:
            best, most = part.reply, found
    return best


async def find_stored(
    index: ProjectIndex,
    matches: list[Match],
    text: str,
    query_vector: np.ndarray,
    threshold: float,
) -> Stored | None:
    """The saved words that answer `text`, or None when that isn't certain."""
    asked = asked_about(text)
    if not asked or not matches:
        return None
    if index.vocabulary is None:
        index.vocabulary = await asyncio.to_thread(Vocabulary, index.entries)
    vocabulary: Vocabulary = index.vocabulary
    weights = {w: vocabulary.weigh(w)[0] for w in asked}

    found: list[tuple[float, float, Match]] = []
    seen: set[int] = set()
    for m in matches:
        if m.entry.item_id in seen:
            continue
        seen.add(m.entry.item_id)
        share = _share(weights, vocabulary.words[m.entry.item_id])
        title = set(_words(m.entry.question or m.entry.answer.lstrip().split("\n", 1)[0]))
        in_title = _share(weights, title)
        needed = CLOSE if len(asked) > 1 else CLOSE_ONE_WORD
        if share > 0.99 and (len(asked) > 1 or in_title > 0.99):
            needed = 0.0
        if share >= MIN_FOUND and m.score >= threshold + needed:
            rank = m.score + WORD_BONUS * share + TITLE_BONUS * in_title
            found.append((rank, share, m))
    found.sort(key=lambda f: -f[0])

    best: tuple[float, float, Stored] | None = None
    sent = Passage("", "")
    for section_rank, share, m in found[:MAX_TRIED]:
        entry = replace(m.entry, from_answer=False)
        if has_other_number(text, "\n".join([entry.question or "", *entry.wordings, entry.answer])):
            continue
        parts, vectors = await _embedded_parts(index, entry)
        for part, vector in zip(parts, vectors, strict=True):
            near = float(vector @ query_vector)
            together = _share(weights, set(_words(f"{part.text} {part.reply}")))
            if together < MIN_FOUND_TOGETHER or misses_the_count(text, part.reply):
                continue
            rank = near + WORD_BONUS * together + section_rank
            if best is None or rank > best[0]:
                sure = m.score >= threshold + SAME_QUESTION and share > 0.99
                best = (rank, near, Stored(Match(entry, m.score), part.reply, sure))
                sent = part
    if best is None:
        return None
    nearest = max(matches, key=lambda m: m.score)
    if nearest.entry.item_id != best[2].match.entry.item_id:
        _, vectors = await _embedded_parts(index, nearest.entry)
        if len(vectors) and float((vectors @ query_vector).max()) > best[1] + CLOSER_ELSEWHERE:
            return None
    stored = best[2]
    entry = stored.match.entry
    if entry.kind != "qa" and sent.text != sent.reply and topic_answer(entry.answer):
        parts, _ = await _embedded_parts(index, entry)
        detail = _detail_they_need(asked, sent, parts)
        if detail:
            stored = replace(stored, text=f"{stored.text}\n\n{detail}")
            sent = Passage(sent.text, stored.text)
    if _SEVERAL.search(text):
        parts, vectors = await _embedded_parts(index, stored.match.entry)
        near_each = [float(v @ query_vector) for v in vectors]
        rest = [r for r in _rest_of_answer(asked, sent, parts, near_each) if r not in stored.text]
        if rest:  # half an answer is not a sure one: Gemini, when there is one, says it in full
            whole = "\n".join([stored.text, *rest[:MAX_ADDED]])
            return replace(stored, text=whole, sure=False)
    return stored
