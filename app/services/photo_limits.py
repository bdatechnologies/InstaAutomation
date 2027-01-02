"""How many files a website visitor may send, so nobody can fill the storage.

Counted per person, not per chat: the signed widget token carries who they are into every new
chat they start. A teammate's reply gives them new photos, and a teammate can set another limit
for one chat or ask for a photo, PDF or video, which no limit stops.
"""

import hashlib
import json
import re
import uuid
from typing import Any

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis, publish_inbox_event
from app.core.security import WidgetVisitor
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project

DAY = 86_400
PHOTOS_AT_ONCE = 5  # until a teammate replies, or a day has passed
PHOTOS_PER_DAY = 20
# Many customers can share one connection (an office, a mobile network), so this is higher.
CONNECTION_PHOTOS_PER_DAY = 60
PROJECT_PHOTOS_PER_DAY = 400
CHAT_PHOTOS_MOST = 100  # the highest limit a teammate can set for one chat

ASK_KINDS = ("photo", "pdf", "video")
ASK_FILES = {"photo": 5, "pdf": 1, "video": 1}
ASK_TRIES = 10  # uploads for one request, also those never sent
ASK_VALID_MS = 7 * DAY * 1000

FULL = "Thanks, we’ve passed your photos to our team. You can add more after they reply."
BUSY = "Photos can’t be sent right now. Please describe it in a message instead."


class FilesRefused(Exception):
    """Not now; the message is shown to the visitor."""

    def __init__(self, message: str, *, full: bool = False) -> None:
        super().__init__(message)
        self.full = full


def person_of(visitor: WidgetVisitor) -> str:
    return visitor.person or visitor.visitor_id


def person_of_chat(lead: Lead) -> str:
    known = (lead.metadata_json or {}).get("person")
    return str(known) if known else lead.subscriber_id.removeprefix("web:")


def _key(project_id: int, scope: str, who: str = "") -> str:
    return f"instaflow:{project_id}:photos:{scope}:{who}"


def _setting(project: Project, key: str, default: int, most: int) -> int:
    value = (project.widget_settings or {}).get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        return default
    return max(1, min(most, value))


def files_on(project: Project) -> bool:
    return (project.widget_settings or {}).get("show_attachments") is not False


def usual_limit(project: Project) -> int:
    return _setting(project, "photo_limit", PHOTOS_AT_ONCE, 20)


def _own_limit(lead: Lead | None) -> int | None:
    """The limit a teammate set for this one chat, or None: the project's usual one counts."""
    own = ((lead.metadata_json or {}) if lead is not None else {}).get("photo_limit")
    if not isinstance(own, int) or isinstance(own, bool) or not 0 <= own <= CHAT_PHOTOS_MOST:
        return None
    return own


async def _count(key: str) -> int:
    return max(0, int(await get_redis().get(key) or 0))


async def photo_state(project: Project, lead: Lead | None, person: str) -> dict[str, Any]:
    """What the visitor and the team see: photos used, the limit, and how many are left.

    A chat with its own limit isn't stopped by the day's: raising it always gives more photos."""
    usual = usual_limit(project)
    own = _own_limit(lead)
    limit = usual if own is None else own
    day_limit = max(limit, _setting(project, "photo_day_limit", PHOTOS_PER_DAY, 100))
    used = await _count(_key(project.id, "used", person))
    today = await _count(_key(project.id, "day", person))
    return {
        "on": files_on(project),
        "used": used,
        "limit": limit,
        "today": today,
        "day_limit": day_limit,
        "usual": usual,
        "custom": own is not None,
        "left": max(0, limit - used if own is not None else min(limit - used, day_limit - today)),
    }


async def _take(key: str) -> int:
    r = get_redis()
    count = int(await r.incr(key))
    if count <= 1 or int(await r.ttl(key)) < 0:
        await r.expire(key, DAY)
    return count


async def give_back(keys: list[str]) -> None:
    r = get_redis()
    for key in keys:
        if await r.exists(key):
            await r.decr(key)


async def take_photo(project: Project, lead: Lead | None, person: str, ip: str) -> list[str]:
    """Count one photo, or raise FilesRefused. Returns what to `give_back` if it can't be saved.

    Counted first and checked after, so many uploads at the same moment can't slip through."""
    state = await photo_state(project, lead, person)
    if state["limit"] == 0:
        raise FilesRefused(BUSY)  # a teammate wants no photos here: a reply won't change that
    # The day's photos are always counted (they matter in this person's other chats), but don't
    # stop a chat that has its own limit.
    checks: list[tuple[str, int | None, bool]] = [
        (_key(project.id, "project"), PROJECT_PHOTOS_PER_DAY, False),
        (_key(project.id, "used", person), state["limit"], True),
        (_key(project.id, "day", person), None if state["custom"] else state["day_limit"], True),
    ]
    if state["limit"] <= state["usual"]:
        checks.append((_key(project.id, "ip", ip), CONNECTION_PHOTOS_PER_DAY, False))
    taken: list[str] = []
    for key, most, theirs in checks:
        taken.append(key)
        count = await _take(key)
        if most is not None and count > most:
            await give_back(taken)
            raise FilesRefused(FULL if theirs else BUSY, full=theirs)
    return taken


async def on_team_reply(project: Project, lead: Lead) -> None:
    """A person answered: the visitor can send new photos."""
    if lead.channel == "web":
        await get_redis().delete(_key(project.id, "used", person_of_chat(lead)))
        await publish_photos(project, lead)


async def publish_photos(project: Project, lead: Lead) -> None:
    state = await photo_state(project, lead, person_of_chat(lead))
    await publish_inbox_event(project.id, lead.subscriber_id, "photos.changed", state)


def set_chat_limit(project: Project, lead: Lead, limit: int) -> None:
    """For this chat only, until it is changed. The project's usual number means no limit of its
    own, so it follows the project again. The caller has locked the contact."""
    meta = {k: v for k, v in (lead.metadata_json or {}).items() if k != "photo_limit"}
    if limit != usual_limit(project):
        meta["photo_limit"] = limit
    lead.metadata_json = meta


# --- Blocked people: also in the other chats they start ---------------------------------------
async def set_blocked(project_id: int, lead: Lead, blocked: bool) -> None:
    if lead.channel != "web":
        return
    key = _key(project_id, "blocked", person_of_chat(lead))
    if blocked:
        await get_redis().set(key, "1", ex=365 * DAY)
    else:
        await get_redis().delete(key)


async def is_blocked(project_id: int, person: str) -> bool:
    return bool(await get_redis().exists(_key(project_id, "blocked", person)))


# --- A teammate asks for a file -----------------------------------------------------------------
def new_ask(kind: str) -> dict[str, Any]:
    return {"type": "ask_file", "kind": kind, "ask": uuid.uuid4().hex[:16]}


async def check_ask(
    db: AsyncSession, project_id: int, subscriber_id: str, ask: str, now_ms: int
) -> str:
    """The kind of file a teammate asked for in this chat with this request, if it still counts.
    Raises FilesRefused."""
    if not ask.isalnum():
        raise FilesRefused("This request isn’t open any more.")
    rows = (
        await db.execute(
            select(Message.role, Message.attachments, Message.created_at_ms).where(
                Message.project_id == project_id,
                Message.subscriber_id == subscriber_id,
                cast(Message.attachments, String).contains(ask),
            )
        )
    ).all()
    kind = ""
    sent = 0
    for role, attachments, at_ms in rows:
        for item in attachments or []:
            if not isinstance(item, dict) or item.get("ask") != ask:
                continue
            if role == "lead":
                sent += 1
            elif role == "agent" and item.get("type") == "ask_file" and now_ms - at_ms < ASK_VALID_MS:
                kind = str(item.get("kind") or "")
    if kind not in ASK_KINDS:
        raise FilesRefused("This request isn’t open any more.")
    if sent >= ASK_FILES[kind]:
        raise FilesRefused("You’ve already sent this. Thank you!")
    return kind


async def open_video_door(ask: str) -> None:
    """A video was asked for: only then does the server take in something that big."""
    await get_redis().set(f"instaflow:video-ask:{ask}", "1", ex=ASK_VALID_MS // 1000)


async def video_door_is_open(ask: str) -> bool:
    return ask.isalnum() and bool(await get_redis().exists(f"instaflow:video-ask:{ask}"))


async def take_ask(project_id: int, ask: str) -> None:
    if await _take(_key(project_id, "ask", ask)) > ASK_TRIES:
        raise FilesRefused("Too many tries. Please ask our team to request it again.")


# --- The same file sent twice is stored once ------------------------------------------------------
def fingerprint(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


async def seen_before(
    db: AsyncSession, project_id: int, person: str, mark: str, ask: str | None
) -> tuple[dict[str, Any] | None, bool]:
    """(the stored file, counts again: it was sent, or uploaded for another request).
    None: not stored, or deleted since."""
    raw = await get_redis().get(_key(project_id, "same", f"{person}:{mark}"))
    if not raw:
        return None, False
    kept = json.loads(raw)
    stored = kept["file"]
    if not kept.get("sent_in"):
        # The message never made it: trying again is free.
        return stored, kept.get("ask") != ask
    still_there = await db.scalar(
        select(Message.id)
        .where(
            Message.project_id == project_id,
            Message.subscriber_id == kept["sent_in"],
            cast(Message.attachments, String).contains(stored["url"]),
        )
        .limit(1)
    )
    return (stored, True) if still_there is not None else (None, False)


async def remember_file(
    project_id: int, person: str, mark: str, stored: dict[str, Any], ask: str | None
) -> None:
    r = get_redis()
    same = _key(project_id, "same", f"{person}:{mark}")
    before = json.loads(await r.get(same) or "{}")
    kept = {"file": stored, "ask": ask}
    if before.get("sent_in") and before["file"]["url"] == stored["url"]:
        kept["sent_in"] = before["sent_in"]
    # An unsent file is cleaned up after a day, so it is forgotten well before that.
    await r.set(same, json.dumps(kept), ex=DAY // 2)
    await r.set(_key(project_id, "url", fingerprint(stored["url"].encode())), same, ex=DAY // 2)


async def file_was_sent(
    project_id: int, url: str, subscriber_id: str, person: str, ask: str | None
) -> dict[str, Any] | None:
    """What we know about the file (its real size), now that it is in a chat. None if this person
    didn't upload it here, or uploaded it for another request (which counts differently)."""
    r = get_redis()
    same = await r.get(_key(project_id, "url", fingerprint(url.encode())))
    if not same or not same.startswith(_key(project_id, "same", f"{person}:")):
        return None
    raw = await r.get(same)
    if not raw:
        return None
    kept: dict[str, Any] = json.loads(raw)
    if kept.get("ask") != ask:
        return None
    await r.set(same, json.dumps({**kept, "sent_in": subscriber_id}), ex=DAY // 2)
    return dict(kept["file"])


# --- Storage used by one chat ----------------------------------------------------------------------
async def chat_storage(
    db: AsyncSession, project_id: int, subscriber_ids: list[str]
) -> dict[str, int]:
    """The files kept for a chat, from the sizes saved with its messages. Each file once."""
    sizes: dict[str, int] = {}
    for attachments in await db.scalars(
        select(Message.attachments).where(
            Message.project_id == project_id,
            Message.subscriber_id.in_(subscriber_ids),
            cast(Message.attachments, String).contains("res.cloudinary.com"),
        )
    ):
        for item in attachments or []:
            url = item.get("url") if isinstance(item, dict) else None
            if isinstance(url, str) and "res.cloudinary.com" in url and item.get("type") != "source":
                size = item.get("size")
                sizes[url] = max(sizes.get(url, 0), size if isinstance(size, int) else 0)
    return {"files": len(sizes), "bytes": sum(sizes.values())}


# --- "It arrived broken": the bot asks for a photo by itself -----------------------------------------
_PROBLEM = re.compile(
    r"\b(broken|damaged?|cracked|torn|defective|faulty|missing item|payment failed|error message"
    r"|wrong (item|product|size|colou?r)|(not|isn'?t) working|doesn'?t work|stopped working"
    r"|show(s|ing) (an )?error|toot gaya|tuta hua|kharab|kaam nahi kar)\b"
)


def shows_a_problem(text: str) -> bool:
    """A photo would help. Plain words, no AI, so it costs nothing."""
    return bool(_PROBLEM.search(" ".join(text.lower().replace("’", "'").split())))


async def bot_ask(project: Project, lead: Lead, text: str) -> list[dict[str, Any]]:
    """The photo card under the bot's answer: once a day per chat, only if a photo can be sent."""
    if lead.channel != "web" or not files_on(project) or not shows_a_problem(text):
        return []
    state = await photo_state(project, lead, person_of_chat(lead))
    if state["left"] == 0:
        return []
    asked = _key(project.id, "bot-asked", lead.subscriber_id)
    if not await get_redis().set(asked, "1", nx=True, ex=DAY):
        return []
    return [new_ask("photo")]
