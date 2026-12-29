"""Cut a piece of knowledge into the small parts that can answer a customer by themselves.

A saved section can be a page long. When no AI rewrites it, the customer must get the sentence,
table row or steps that answer them, not the page.
"""

import re
from dataclasses import dataclass

from app.services.bot.ingest import topic_phrasings

SHORT_LINE = 10  # words: a line this short without a full stop is a heading
ENOUGH_WORDS = 15  # an answer shorter than this also gets the sentence after it
MAX_WORDS = 130
MAX_ROWS = 8

_ANSWER_RE = re.compile(r"^(?P<indent>[ \t]*)answer:[ \t]*(?P<rest>.*)$", re.MULTILINE)
_STEP_RE = re.compile(
    r"^\s*-\s*step:.*\n\s*title:\s*(?P<title>.+)\n\s*description:\s*(?P<text>.+)$", re.MULTILINE
)
_DETAIL_RE = re.compile(r'^\s+-\s+(?!id:|step:)(?P<text>.+)$', re.MULTILINE)
_DETAILS_RE = re.compile(r"^\s*details:\s*$", re.MULTILINE)
_SENTENCE_RE = re.compile(r"(?<=[.!?।])\s+(?=[\"'(\[₹$]?[A-Z0-9\u0900-\u0dff])")
_ABBREVIATION_RE = re.compile(
    r"\b(?:rs|no|dr|mr|mrs|ms|st|vs|etc|e\.g|i\.e|approx|inc|ltd)\.$", re.IGNORECASE
)
_LIST_MARK_RE = re.compile(r"^\s*(?:[-*•‣●▪–]|\d{1,2}[.)])\s+")


@dataclass(frozen=True)
class Passage:
    text: str  # what it is about: compared with the question
    reply: str  # what the customer gets


def topic_answer(chunk: str) -> str | None:
    """The "answer:" text of one topic of a topic file, unfolded into plain sentences."""
    m = _ANSWER_RE.search(chunk)
    if m is None:
        return None
    rest = m.group("rest").strip()
    if rest and rest[0] not in ">|":
        return rest.strip("\"'") or None
    indent = len(m.group("indent"))
    lines: list[str] = []
    for line in chunk[m.end() :].splitlines()[1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        lines.append(line.strip())
    text = " ".join(part for part in lines if part)
    return text or None


def _clean(value: str) -> str:
    return value.strip().strip("\"'").replace('\\"', '"').strip()


def _topic_passages(chunk: str, answer: str) -> list[Passage]:
    steps = [(_clean(m["title"]), _clean(m["text"])) for m in _STEP_RE.finditer(chunk)]
    numbered = "\n".join(f"{i}. **{t}:** {d}" for i, (t, d) in enumerate(steps, start=1))
    full = f"{answer}\n\n{numbered}" if steps else answer
    if len(full.split()) > MAX_WORDS:  # too long to send whole: the steps by name
        titles = "\n".join(f"{i}. {t}" for i, (t, _) in enumerate(steps, start=1))
        full = f"{answer}\n\n{titles}" if steps else answer
    out = [Passage(q, full) for q in topic_phrasings(chunk)]
    out.append(Passage(answer, answer))
    out += [Passage(f"{title}. {text}", numbered) for title, text in steps]
    details = _DETAILS_RE.search(chunk)
    if details:
        out += [
            Passage(_clean(m["text"]), _clean(m["text"]))
            for m in _DETAIL_RE.finditer(chunk, details.end())
        ]
    return out


def sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE_RE.split(text):
        if out and _ABBREVIATION_RE.search(out[-1]):
            out[-1] = f"{out[-1]} {part}"  # "Rs. 499" is not two sentences
        else:
            out.append(part.strip())
    return [s for s in out if s]


def _unwrapped(chunk: str) -> list[str]:
    """Lines, with one that a PDF broke in the middle of a sentence joined again."""
    lines: list[str] = []
    for line in (raw.strip() for raw in chunk.splitlines()):
        if not line:
            continue
        broken = lines and lines[-1][-1] not in ".!?:।|" and line[0].islower()
        if broken and " | " not in line and " | " not in lines[-1]:
            lines[-1] = f"{lines[-1]} {line}"
        else:
            lines.append(line)
    return lines


def _is_heading(line: str) -> bool:
    return len(line.split()) <= SHORT_LINE and line[-1] not in ".!।,;" and " | " not in line


def _table_passages(rows: list[list[str]], title: str) -> list[Passage]:
    head = rows[0]
    has_head = len(rows) > 1 and all(c and not any(x.isdigit() for x in c) for c in head)
    body = rows[1:] if has_head else rows
    if has_head and [c.lower() for c in head[:2]] in (["question", "answer"], ["q", "a"]):
        out = []
        for row in body:
            question, answer = row[0], row[1] if len(row) > 1 else ""
            out += [Passage(question, _start_of(answer)), *_prose_passages([answer], question)]
        return out

    def shown(row: list[str]) -> str:
        cells = [(head[i] if has_head and i < len(head) else "", c) for i, c in enumerate(row)]
        rest = [(name, c) for name, c in cells[1:] if c]
        if len(rest) <= 1:
            return f"**{row[0]}:** {rest[0][1]}" if rest else row[0]
        return f"**{row[0]}:** " + ", ".join(f"{n} {c}" if n else c for n, c in rest)

    lines = [shown(row) for row in body]
    about = f"{title} {' '.join(head) if has_head else ''}".strip()
    out = [Passage(f"{about} {line}", line) for line in lines]
    whole = "\n".join(f"- {line}" for line in lines[:MAX_ROWS])
    if len(lines) > 1:
        out.append(Passage(about, whole))
    return out


def _start_of(text: str) -> str:
    """Whole sentences from the start of `text`, until there is enough to be an answer."""
    taken: list[str] = []
    for sentence in sentences(text):
        if taken and sum(len(s.split()) for s in [*taken, sentence]) > MAX_WORDS // 2:
            break
        taken.append(sentence)
        if sum(len(s.split()) for s in taken) >= ENOUGH_WORDS:
            break
    return " ".join(taken)


def _prose_passages(lines: list[str], title: str) -> list[Passage]:
    out: list[Passage] = []
    for number, line in enumerate(lines):
        after = lines[number + 1] if number + 1 < len(lines) else ""
        if _is_heading(line):
            if after and not _is_heading(after):
                out.append(Passage(line, _start_of(after)))
            continue
        parts = sentences(line)
        before = lines[number - 1] if number and _is_heading(lines[number - 1]) else ""
        for i, part in enumerate(parts):
            taken = part
            for more in parts[i + 1 :]:
                if len(taken.split()) >= ENOUGH_WORDS:
                    break
                taken = f"{taken} {more}"
            out.append(Passage(f"{before}. {part}" if before and not i else part, taken))
    if not out and lines:  # only short lines: "Mon-Sat 9 to 7", "Sunday closed"
        listed = [_LIST_MARK_RE.sub("", x) for x in lines if x != title][:MAX_ROWS]
        whole = "\n".join(f"- {x}" for x in listed) if len(listed) > 1 else " ".join(listed)
        out = [Passage(f"{title} {x}", x if ":" in x else whole) for x in listed]
        out.append(Passage(title, whole))
    return [p for p in out if p.reply]


def passages(chunk: str) -> list[Passage]:
    """Everything in this piece of knowledge that could be sent as an answer."""
    answer = topic_answer(chunk)
    if answer:
        return _topic_passages(chunk, answer)
    lines = _unwrapped(chunk)
    title = lines[0] if lines and _is_heading(lines[0]) else ""
    out: list[Passage] = []
    prose: list[str] = []
    table: list[list[str]] = []

    def flush() -> None:
        nonlocal prose, table
        if table:
            out.extend(_table_passages(table, title))
        if prose:
            out.extend(_prose_passages(prose, title))
        prose, table = [], []

    for line in lines:
        if " | " in line:
            if prose:
                if all(_is_heading(x) for x in prose):  # they name the table
                    title = " ".join(prose)
                    prose = []
                else:
                    flush()
            table.append([c.strip() for c in line.split("|")])
        else:
            if table:
                flush()
            prose.append(line)
    flush()
    return [
        Passage(p.text, " ".join(p.reply.split(" ")[:MAX_WORDS])) for p in out if p.reply.strip()
    ]
