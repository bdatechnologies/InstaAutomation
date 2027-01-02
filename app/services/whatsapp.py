"""WhatsApp (linked like WhatsApp Web): talk to the WhatsApp service and keep chats in the inbox.

The `whatsapp` container holds the linked phone sessions. It tells us about status changes
and new messages (`/api/internal/whatsapp/event`), and we ask it for QR codes and to send
replies. Only this module calls it.

Safety: this is not WhatsApp's official API, so numbers that look like spam can be banned. We
only ever answer people who wrote first (no new chats can be started from here), cap replies
per day with a slow warm-up for newly linked numbers, hold back repeated follow-ups, and the service types for a moment and
spaces messages out before each send.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.live import tell_after_commit
from app.core.redis import get_redis, publish_inbox_event
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import tickets as ticket_svc
from app.services.conversations import (
    add_contact,
    already_saved,
    lock_lead,
    mark_receipt,
    publish_status,
    reopen_on_message,
)
from app.services.media import contact_photo
from app.services.media.attachments import DOCUMENT_TYPES, AttachmentError, store_attachment
from app.services.media.cleanup import delete_unused_media
from app.services.project_lock import lock_project

logger = logging.getLogger(__name__)

SUBSCRIBER_PREFIX = "wa:"
DAY_MS = 86_400_000

# Warm-up: a freshly linked number may send WARMUP_START replies a day, WARMUP_STEP more after
# each day it was used, up to DAILY_MAX. Real conversations rarely need more; spam-like bursts
# get banned. The owner can move ahead of it, or above DAILY_MAX afterwards, at their own risk.
WARMUP_START = 40
WARMUP_STEP = 20
DAILY_MAX = 250
OWN_RISK_MAX = 500
WARMUP_DAYS = 1 + -(-(DAILY_MAX - WARMUP_START) // WARMUP_STEP)

# The same words typed to this many people in a day look like a broadcast.
SAME_TEXT_PEOPLE = 5


class WhatsAppError(Exception):
    """The WhatsApp service is unreachable or refused (message is safe to show to the team)."""


class WhatsAppUnsure(WhatsAppError):
    """No answer came back: the message may have gone out or not."""


MAX_TEXT = 4000  # one message sent from here
MAX_TEXT_IN = 8000
MAX_CAPTION = 1024  # the words under a photo or file


def shortened(text: str) -> str:
    """An automatic message that fits. What the Inbox shows is then what they really got."""
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1].rstrip() + "…"


# --- Settings stored on the project -------------------------------------------------------------


def wa_settings(project: Project) -> dict[str, Any]:
    return dict(project.whatsapp_settings or {})


def is_linked(project: Project) -> bool:
    return wa_settings(project).get("status") == "linked"


def bot_enabled(project: Project) -> bool:
    s = wa_settings(project)
    return bool(s.get("bot_enabled", True)) and not s.get("paused")


def paused(project: Project) -> bool:
    """"Pause automatic replies": the bot, the rules and the automations send nothing."""
    return bool(wa_settings(project).get("paused"))


def limit_on_day(day: int) -> int:
    return min(DAILY_MAX, WARMUP_START + WARMUP_STEP * (max(1, day) - 1))


async def earned_day(db: AsyncSession, project: Project, now_ms: int) -> int:
    """The warm-up day this number got to by itself: 1, plus every earlier day it was used.

    Days without a message don't count: a number left alone isn't getting established."""
    since = int(wa_settings(project).get("linked_at_ms") or now_ms)
    today = now_ms - now_ms % DAY_MS
    used = await db.scalar(
        select(func.count(distinct(Message.created_at_ms // DAY_MS))).where(
            Message.project_id == project.id,
            Message.subscriber_id.startswith(SUBSCRIBER_PREFIX),
            Message.role != "lead",
            Message.created_at_ms >= since,
            Message.created_at_ms < today,
        )
    )
    return min(WARMUP_DAYS, 1 + int(used or 0))


def warm_day(project: Project, earned: int) -> int:
    """The day whose limit applies: the earned one, moved by the owner's own choice."""
    shift = int(wa_settings(project).get("warm_shift") or 0)
    return max(1, min(WARMUP_DAYS, earned + shift))


async def daily_limit(db: AsyncSession, project: Project, now_ms: int) -> int:
    earned = await earned_day(db, project, now_ms)
    day = warm_day(project, earned)
    if earned >= WARMUP_DAYS and day >= WARMUP_DAYS:
        chosen = int(wa_settings(project).get("max_per_day") or DAILY_MAX)
        return max(DAILY_MAX, min(OWN_RISK_MAX, chosen))
    return limit_on_day(day)


def _day_key(project_id: int, now_ms: int) -> str:
    day = datetime.fromtimestamp(now_ms / 1000, tz=UTC).strftime("%Y%m%d")
    return f"instaflow:{project_id}:wa:sent:{day}"


async def sent_today(project_id: int, now_ms: int) -> int:
    return int(await get_redis().get(_day_key(project_id, now_ms)) or 0)


async def take_send_slot(db: AsyncSession, project: Project, now_ms: int) -> bool:
    """Count one outgoing message; False once today's limit is reached."""
    key = _day_key(project.id, now_ms)
    count = int(await get_redis().incr(key))
    if count == 1:
        await get_redis().expire(key, 2 * 86_400)
    if count > await daily_limit(db, project, now_ms):
        await get_redis().decr(key)
        return False
    return True


async def followup_block(
    db: AsyncSession, project: Project, lead: Lead, now_ms: int
) -> str | None:
    """Why an automatic message may not go to someone who went quiet a day or more ago.

    Unasked messages are what people report, and reports are what gets a number banned: one
    follow-up at most, until they write again. None = fine to send."""
    quiet_from = int(lead.last_inbound_at or 0) + DAY_MS
    if now_ms < quiet_from:
        return None
    if not wa_settings(project).get("followups", True):
        return "automatic WhatsApp follow-ups are switched off"
    already = await db.scalar(
        select(Message.id)
        .where(
            Message.project_id == project.id,
            Message.subscriber_id == lead.subscriber_id,
            Message.role == "bot",
            Message.created_at_ms >= quiet_from,
        )
        .limit(1)
    )
    return "they haven't answered the last follow-up" if already is not None else None


async def warnings(
    db: AsyncSession, project: Project, state: str, now_ms: int
) -> list[dict[str, str]]:
    """What could get this number restricted right now, in plain words, most serious first."""
    s = wa_settings(project)
    out: list[dict[str, str]] = []
    if state == "off" and s.get("error"):
        out.append(
            {
                "level": "high",
                "title": "WhatsApp unlinked this number",
                "text": "If you didn't do this yourself, open WhatsApp on the phone and look for "
                "a warning there first. Connecting again and again makes a restriction worse.",
            }
        )
    if state != "linked":
        return out
    sent, limit = await sent_today(project.id, now_ms), await daily_limit(db, project, now_ms)
    if sent >= limit:
        out.append(
            {
                "level": "high",
                "title": "Today's limit is reached",
                "text": "Nothing more goes out from here today. New chats still arrive and wait "
                "for a person. You can answer them on the phone.",
            }
        )
    elif sent >= limit * 0.8:
        out.append(
            {
                "level": "medium",
                "title": f"Only {limit - sent} messages left today",
                "text": "When they run out, the bot and the Inbox stop sending until tomorrow.",
            }
        )
    repeated = await db.scalar(
        select(func.count(distinct(Message.subscriber_id)))
        .where(
            Message.project_id == project.id,
            Message.subscriber_id.startswith(SUBSCRIBER_PREFIX),
            Message.role == "agent",
            func.length(Message.text) >= 20,
            Message.created_at_ms >= now_ms - DAY_MS,
        )
        .group_by(Message.text)
        .order_by(func.count(distinct(Message.subscriber_id)).desc())
        .limit(1)
    )
    if repeated and repeated >= SAME_TEXT_PEOPLE:
        out.append(
            {
                "level": "high",
                "title": f"The same message went to {repeated} people",
                "text": "WhatsApp treats copies of one message as spam. Change the words for "
                "each person, or wait for them to write to you.",
            }
        )
    if int(s.get("warm_shift") or 0) > 0 and await earned_day(db, project, now_ms) < WARMUP_DAYS:
        out.append(
            {
                "level": "medium",
                "title": "You are ahead of the safe schedule",
                "text": "You raised the limit yourself. Lower it if replies slow down or anyone "
                "says they didn't expect your message.",
            }
        )
    return out


# --- The service --------------------------------------------------------------------------------


def _client() -> httpx.AsyncClient:
    s = get_settings()
    return httpx.AsyncClient(
        base_url=s.WHATSAPP_SERVICE_URL.rstrip("/"),
        headers={"x-whatsapp-secret": s.WHATSAPP_SERVICE_SECRET},
        timeout=30,
    )


def service_configured() -> bool:
    return bool(get_settings().WHATSAPP_SERVICE_SECRET)


async def _call(
    method: str, path: str, json: dict[str, Any] | None = None, timeout: float = 30
) -> dict[str, Any]:
    if not service_configured():
        raise WhatsAppError("WhatsApp isn't set up on this server yet (WHATSAPP_SERVICE_SECRET).")
    try:
        async with _client() as client:
            res = await client.request(method, path, json=json, timeout=timeout)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        raise WhatsAppError("The WhatsApp service isn't reachable right now. Try again.") from exc
    except httpx.HTTPError as exc:
        raise WhatsAppUnsure(
            "WhatsApp didn't answer in time. Look at the chat on the phone before trying again."
            if "/send" in path
            else "The WhatsApp service isn't reachable right now. Try again."
        ) from exc
    if res.status_code != 200:
        raise WhatsAppError(f"The WhatsApp service answered {res.status_code}.")
    data: dict[str, Any] = res.json()
    return data


async def service_status(project_id: int) -> dict[str, Any]:
    return await _call("GET", f"/sessions/{project_id}", timeout=3)  # a page waits for it


async def service_start(
    project_id: int,
    phone: str = "",
    restart: bool = False,
    mode: str = "qr",
    import_contacts: bool = False,
) -> dict[str, Any]:
    return await _call(
        "POST",
        f"/sessions/{project_id}/start",
        {"phone": phone, "restart": restart, "mode": mode, "import_contacts": import_contacts},
    )


async def service_logout(project_id: int) -> dict[str, Any]:
    return await _call("POST", f"/sessions/{project_id}/logout")


async def send_text(
    db: AsyncSession,
    project: Project,
    lead: Lead,
    text: str,
    now_ms: int,
    file: dict[str, Any] | None = None,
) -> str | None:
    """Send a reply to this chat. Returns WhatsApp's message id. Raises WhatsAppError.

    `file`: a photo, video or document from our own storage, sent as itself with `text` under
    it."""
    chat = str((lead.metadata_json or {}).get("wa_chat") or "")
    if not chat:
        raise WhatsAppError("This contact has no WhatsApp chat to reply to.")
    if not is_linked(project):
        raise WhatsAppError("WhatsApp is not connected. Connect it in Settings → Channels.")
    if len(text) > MAX_TEXT:
        raise WhatsAppError(
            f"A WhatsApp message can have up to {MAX_TEXT:,} characters. Send it in parts."
        )
    if file is not None and len(text) > MAX_CAPTION:
        raise WhatsAppError(
            f"The words under a photo or file can have up to {MAX_CAPTION:,} characters. "
            "Send the file first, then the text."
        )
    if not await take_send_slot(db, project, now_ms):
        raise WhatsAppError(
            f"Today's WhatsApp limit ({await daily_limit(db, project, now_ms)} messages) is reached. It "
            "protects your number from being flagged as spam. Reply from the phone, or wait "
            "until tomorrow."
        )
    try:
        if file is None:
            data = await _call("POST", f"/sessions/{project.id}/send", {"chat": chat, "text": text})
        else:
            data = await _call(
                "POST",
                f"/sessions/{project.id}/sendfile",
                {"chat": chat, "text": text, "url": file["url"], "name": file.get("name") or ""},
                timeout=120,  # fetched from the storage, then put on WhatsApp
            )
    except WhatsAppUnsure:
        raise  # it may have gone out, so it counts
    except WhatsAppError:
        await get_redis().decr(_day_key(project.id, now_ms))
        raise
    if not data.get("ok"):
        await get_redis().decr(_day_key(project.id, now_ms))  # not sent: give the slot back
        raise WhatsAppError(str(data.get("reason") or "WhatsApp didn't send the message."))
    return str(data.get("id") or "") or None


# --- Events from the service ----------------------------------------------------------------


async def apply_status(db: AsyncSession, project: Project, event: dict[str, Any]) -> None:
    await lock_project(db, project)  # a teammate may be saving settings right now
    s = wa_settings(project)
    old_photo = s.get("self_photo")
    status = str(event.get("status") or "off")
    now_ms = int(time.time() * 1000)
    if status == "linked":
        number = str(event.get("self_number") or "")
        if s.get("self_number") != number or not s.get("linked_at_ms"):
            s["linked_at_ms"] = now_ms  # a new number starts its warm-up again
            s.pop("warm_shift", None)
            s.pop("max_per_day", None)
        if s.get("phone_number", s.get("self_number")) != number:
            for key in ("self_photo", "self_photo_key", "phone_name"):
                s.pop(key, None)  # someone else's face
        s["phone_number"] = number
        s["self_number"] = number
        s["self_name"] = str(event.get("self_name") or "")[:120]
        if s["self_name"]:
            s["phone_name"] = s["self_name"]
        s["error"] = ""
    elif status == "off":
        s.pop("self_number", None)
        s.pop("self_name", None)  # phone_name and self_photo stay: old messages still show them
        s.pop("linked_at_ms", None)
        s.pop("warm_shift", None)
        s.pop("max_per_day", None)
        s.pop("known_numbers", None)  # a new phone has its own contacts
    if status in ("linked", "off", "error", "connecting"):
        s["status"] = status
        if event.get("error") is not None:
            s["error"] = str(event.get("error") or "")[:300]
    s["checked_at_ms"] = now_ms
    project.whatsapp_settings = s
    tell_after_commit(db, "whatsapp")  # open Channels pages show it without a refresh
    await db.commit()
    if old_photo and not s.get("self_photo"):
        await delete_unused_media(db, [old_photo])


async def save_self_name(db: AsyncSession, project: Project, name: str) -> None:
    """Right after linking WhatsApp may not know the account's own name yet: it comes later."""
    await lock_project(db, project)
    s = wa_settings(project)
    if name and s.get("self_number") and s.get("phone_name") != name:
        s["self_name"] = s["phone_name"] = name
        project.whatsapp_settings = s
    await db.commit()


async def save_self_photo(db: AsyncSession, project: Project, url: str) -> bool:
    """The linked number's own WhatsApp photo, shown next to what was sent from the phone."""
    number = wa_settings(project).get("self_number")
    known = str(wa_settings(project).get("self_photo_key") or "")
    new = await contact_photo.copy_of(project.id, url, contact_photo.WHATSAPP_HOSTS, known)
    if new is None:
        return False
    await lock_project(db, project)
    s = wa_settings(project)
    if not number or s.get("self_number") != number:
        await db.commit()  # disconnected, or another phone linked, meanwhile
        await delete_unused_media(db, [new[0]])
        return False
    old = s.get("self_photo")
    s["self_photo"], s["self_photo_key"] = new
    project.whatsapp_settings = s
    await db.commit()
    if old:
        await delete_unused_media(db, [old])
    return True


def phone_sender(project: Project) -> dict[str, Any]:
    """Who sent a message typed on the phone itself: the linked WhatsApp account. Which teammate
    held the phone, WhatsApp doesn't say."""
    s = wa_settings(project)
    name = str(s.get("phone_name") or s.get("self_name") or "").strip()
    initials = "".join(part[0] for part in name.split()[:2]).upper()
    return {
        "name": f"{name} · Phone" if name else "Phone",
        "initials": initials or "P",
        "avatar_url": s.get("self_photo"),
    }


MAX_KNOWN = 5000


async def apply_ack(db: AsyncSession, project: Project, mid: str, ack: int) -> bool:
    """WhatsApp's ticks for one of our messages: move the chat's delivered / read marks.

    The marks are times (the message's own time), shared with website chats, so the Inbox
    shows a grey double tick once a reply reaches their phone and blue once they read it.
    Later marks also cover every earlier reply, as on WhatsApp. Returns True if a mark moved.
    """
    if ack < 2 or not mid:
        return False
    msg = await db.scalar(
        select(Message).where(Message.project_id == project.id, Message.mid == mid)
    )
    if msg is None or msg.role == "lead":
        return False
    lead = await db.scalar(
        select(Lead).where(
            Lead.project_id == project.id, Lead.subscriber_id == msg.subscriber_id
        )
    )
    if lead is None:
        return False
    return await mark_receipt(db, project.id, lead, int(msg.created_at_ms), seen=ack >= 3)


async def save_known_contacts(db: AsyncSession, project: Project, numbers: list[str]) -> int:
    """"Import existing contacts": people already on the phone, whom the bot never answers."""
    clean = sorted({"".join(ch for ch in n if ch.isdigit())[:20] for n in numbers} - {""})
    await lock_project(db, project)  # a teammate may be saving settings right now
    s = wa_settings(project)
    s["known_numbers"] = clean[:MAX_KNOWN]
    project.whatsapp_settings = s
    await db.commit()
    return len(s["known_numbers"])


def is_known_contact(project: Project, number: str) -> bool:
    return bool(number) and number in set(wa_settings(project).get("known_numbers") or [])


def is_wanted(project: Project, text: str) -> bool:
    """False for a new person's message to leave out: "only save chats with a keyword"."""
    from app.services.chatbot_rules import matches_keywords

    s = wa_settings(project)
    return not s.get("keyword_only") or matches_keywords(text, str(s.get("keywords") or ""), "any")


def subscriber_id_for(number: str, chat: str) -> str:
    key = number or chat.split("@", 1)[0]
    return f"{SUBSCRIBER_PREFIX}{key}"[:128]


async def find_contact(
    db: AsyncSession, project: Project, number: str, chat: str
) -> Lead | None:
    """The contact of this WhatsApp chat. A chat with a hidden number ("...@lid") sometimes comes
    without the real one: then it is found by the chat, or one person would become two."""
    lead = await db.scalar(
        select(Lead).where(
            Lead.project_id == project.id, Lead.subscriber_id == subscriber_id_for(number, chat)
        )
    )
    if lead is None and chat.endswith("@lid"):
        lead = await db.scalar(
            select(Lead)
            .where(
                Lead.project_id == project.id,
                Lead.channel == "whatsapp",
                Lead.metadata_json["wa_chat"].as_string() == chat,
            )
            .order_by(Lead.created_at)
            .limit(1)
        )
    return lead


def real_number(number: str, chat: str) -> str:
    """The phone number, unless it is only the inside id of a hidden-number chat."""
    clean = "".join(ch for ch in number if ch.isdigit())[:20]
    return "" if chat.endswith("@lid") and clean == chat.split("@", 1)[0] else clean


# --- Profile photos -------------------------------------------------------------------------

PHOTO_BATCH = 50


async def save_photo(db: AsyncSession, project: Project, event: dict[str, Any]) -> bool:
    """A contact's WhatsApp photo arrived. Returns True if the chat's photo changed."""
    chat = str(event.get("chat") or "")
    lead = await find_contact(db, project, real_number(str(event.get("number") or ""), chat), chat)
    if lead is None:
        return False
    return await contact_photo.save_contact_photo(
        db, project.id, lead, str(event.get("url") or ""), contact_photo.WHATSAPP_HOSTS
    )


async def request_missing_photos(db: AsyncSession, project: Project) -> int:
    """Ask the service for photos of recent chats without a saved one (they arrive later)."""
    leads = await db.scalars(
        select(Lead)
        .where(Lead.project_id == project.id, Lead.channel == "whatsapp")
        .order_by(Lead.last_inbound_at.desc().nulls_last())
        .limit(500)
    )
    chats = [
        {
            "chat": (lead.metadata_json or {})["wa_chat"],
            "number": lead.subscriber_id.removeprefix(SUBSCRIBER_PREFIX),
        }
        for lead in leads
        if (lead.metadata_json or {}).get("wa_chat")
        and not contact_photo.has_copy(lead)
    ][:PHOTO_BATCH]
    if not chats:
        return 0
    try:
        await _call("POST", f"/sessions/{project.id}/photos", {"chats": chats})
    except WhatsAppError as exc:
        logger.info("Could not ask for WhatsApp photos: %s", exc)
        return 0
    return len(chats)


# How the service names what it can't pass on (whatsapp/lib.mjs), before any caption.
_MEDIA = re.compile(r"^\(Sent [^()\n]{1,60} on WhatsApp\. [^()\n]{1,80} to see it\.\)")


# A location or contact, as whatsapp/lib.mjs writes it: for a person to answer, not the bot.
_CARD = re.compile(r"^📍 (Live location \(where it started\)|Location)\n|^👤 Contacts?\n")


# What can be fetched: a location or contact card has no file.
_HAS_FILE = re.compile(r"^\(Sent a (photo|video|voice note|file|sticker) on WhatsApp\. ")
MAX_MEDIA_BYTES = 15 * 1024 * 1024  # the same as in whatsapp/lib.mjs
CHAT_FILES_PER_DAY = 100  # one person can't fill the free storage
PROJECT_FILES_PER_DAY = 500
MEDIA_BATCH = 30
MEDIA_DAYS = 7


_DOCUMENT_MIMES = {
    "application/pdf": "pdf",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "text/csv": "csv",
    "text/plain": "txt",
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
}


def _document_name(name: str, words: str, mime: str) -> str:
    """WhatsApp can hand over a PDF without its name. The words of such a message are the name;
    otherwise what kind of file it is gives the ending, without which it would be refused."""
    for known in (name, words if "\n" not in words else ""):
        if "." in known and known.rsplit(".", 1)[-1].lower() in DOCUMENT_TYPES:
            return known
    ending = _DOCUMENT_MIMES.get(mime)
    # A name with another ending (.exe) keeps it, and is refused.
    return f"{name or 'Document'}.{ending}" if ending and "." not in name else name


def _files_key(project_id: int, who: str) -> str:
    return f"instaflow:{project_id}:wa:files:{who}:{int(time.time() * 1000) // DAY_MS}"


async def message_without_file(db: AsyncSession, project: Project, mid: str) -> Message | None:
    """The saved message whose photo, video or file isn't here yet. None for chats that aren't
    kept (family and friends), so nothing of theirs is ever downloaded."""
    message = await db.scalar(
        select(Message).where(Message.project_id == project.id, Message.mid == mid)
    )
    if message is None or message.attachments or not _HAS_FILE.match(message.text or ""):
        return None
    r = get_redis()
    for who, most in ((message.subscriber_id, CHAT_FILES_PER_DAY), ("", PROJECT_FILES_PER_DAY)):
        if int(await r.get(_files_key(project.id, who)) or 0) >= most:
            return None
    return message


async def save_media(
    db: AsyncSession, project: Project, mid: str, content: bytes, mime: str, name: str
) -> tuple[bool, list[str]]:
    """Put the photo, video, voice note or file in its message, in place of the note.

    Returns (saved, files to delete again). Anything we can't keep leaves the note as it is."""
    message = await message_without_file(db, project, mid)
    mime = mime.split(";")[0].strip().lower()
    if message is None or not content or "svg" in mime or "html" in mime:
        return False, []
    subscriber_id = message.subscriber_id
    if not mime.startswith(("image/", "video/", "audio/")):
        name = _document_name(name, _MEDIA.sub("", message.text).strip(), mime)
    await db.commit()  # the upload takes a while: hold nothing meanwhile
    try:
        stored = await store_attachment(
            content, name, mime, folder=f"instaflow/whatsapp/{project.id}",
            max_bytes=MAX_MEDIA_BYTES, allow_video=True,
        )
    except AttachmentError as exc:
        logger.info("WhatsApp file not kept (project %s): %s", project.id, exc)
        return False, []
    lead = await db.scalar(
        select(Lead).where(Lead.project_id == project.id, Lead.subscriber_id == subscriber_id)
    )
    if lead is not None:
        await lock_lead(db, lead)
    message = await db.scalar(
        select(Message)
        .where(Message.project_id == project.id, Message.mid == mid)
        .execution_options(populate_existing=True)
    )
    if lead is None or message is None or message.attachments:
        await db.commit()
        return False, [str(stored["url"])]  # deleted, or sent twice, during the upload
    kind = "audio" if mime.startswith("audio/") else str(stored["media_type"])
    file: dict[str, Any] = {"type": kind, "url": stored["url"], "size": stored["size"]}
    if name:
        file["name"] = stored["name"]
    message.attachments = [file]
    words = _MEDIA.sub("", message.text).strip()
    message.text = "" if words == name else words  # the file shows its own name
    await db.commit()
    r = get_redis()
    for who in (subscriber_id, ""):
        await r.incr(_files_key(project.id, who))
        await r.expire(_files_key(project.id, who), 2 * DAY_MS // 1000)
    await publish_inbox_event(project.id, subscriber_id, "message.file", {"mid": mid})
    return True, []


async def request_missing_media(db: AsyncSession, project: Project) -> int:
    """Ask the service for recent photos and files that never came (it was restarting)."""
    rows = await db.execute(
        select(Message.mid, Message.text)
        .join(
            Lead,
            (Lead.project_id == Message.project_id)
            & (Lead.subscriber_id == Message.subscriber_id),
        )
        .where(
            Message.project_id == project.id,
            Lead.channel == "whatsapp",
            Message.mid.is_not(None),
            Message.created_at_ms > int(time.time() * 1000) - MEDIA_DAYS * DAY_MS,
            Message.text.like("(Sent a % on WhatsApp.%"),
        )
        .order_by(Message.created_at_ms.desc())
        .limit(MEDIA_BATCH * 2)
    )
    ids = [str(mid) for mid, text in rows if _HAS_FILE.match(text)][:MEDIA_BATCH]
    if not ids:
        return 0
    try:
        await _call("POST", f"/sessions/{project.id}/media", {"ids": ids})
    except WhatsAppError as exc:
        logger.info("Could not ask for WhatsApp files: %s", exc)
        return 0
    return len(ids)


async def import_message(
    db: AsyncSession, project: Project, event: dict[str, Any]
) -> tuple[Lead, str] | None:
    """Save one WhatsApp message. Returns (lead, text) when the bot may answer it."""
    from app.services.bot.respond import flag_if_unanswered

    mid = str(event.get("id") or "")[:256] or None
    if mid:
        dup = await db.scalar(
            select(Message.id).where(Message.project_id == project.id, Message.mid == mid)
        )
        if dup is not None:
            await flag_if_unanswered(db, project, str(mid))
            return None
    chat = str(event.get("chat") or "")
    number = real_number(str(event.get("number") or ""), chat)
    text = str(event.get("text") or "").strip()[:MAX_TEXT_IN]
    if not chat or not text:
        return None
    from_me = bool(event.get("from_me"))
    now_ms = int(time.time() * 1000)
    lead = await find_contact(db, project, number, chat)
    subscriber_id = lead.subscriber_id if lead else subscriber_id_for(number, chat)
    if from_me:
        # Typed on the phone itself. Only kept for chats a customer started here (never for
        # friends and family the owner messages first), and it pauses the bot like any reply.
        if lead is None:
            return None
        await lock_lead(db, lead)
        lead.bot_paused_at = now_ms
        lead.needs_human = False
        db.add(
            Message(
                project_id=project.id,
                subscriber_id=subscriber_id,
                role="agent",
                text=text,
                mid=mid,
                author=None,
                created_at_ms=now_ms,
            )
        )
        await db.commit()
        await publish_inbox_event(
            project.id,
            subscriber_id,
            "message.created",
            {"role": "agent", "text": text, "mid": mid, "created_at_ms": now_ms, "via": "phone"},
        )
        return None

    if lead is None and not is_wanted(project, text):
        return None  # someone private: nothing about them is kept
    name = str(event.get("name") or "").strip()[:256]
    prior_lead_missing = False
    if lead is None:
        lead, prior_lead_missing = await add_contact(
            db,
            Lead(
                project_id=project.id,
                subscriber_id=subscriber_id,
                channel="whatsapp",
                first_name=name or (f"+{number}" if number else "WhatsApp contact"),
            ),
        )
    elif name and (not lead.first_name or lead.first_name.startswith("+")):
        lead.first_name = name
    await lock_lead(db, lead)
    if await already_saved(db, project.id, mid):
        return None  # sent again while the first try was still being saved
    meta = dict(lead.metadata_json or {})
    meta["wa_chat"] = chat
    if number:
        meta["phone"] = f"+{number}"
    meta.setdefault("entry_source", "WhatsApp")
    if prior_lead_missing and is_known_contact(project, number):
        meta["wa_known"] = True  # was already in the phone's chats: the bot stays quiet
    lead.metadata_json = meta
    lead.last_inbound_at = now_ms
    reopened = reopen_on_message(lead, now_ms)
    ticket_changed = await ticket_svc.on_customer_message(db, project.id, subscriber_id, now_ms)
    prior = await db.scalar(
        select(Message.id).where(
            Message.project_id == project.id,
            Message.subscriber_id == subscriber_id,
            Message.role == "lead",
        )
    )
    db.add(
        Message(
            project_id=project.id,
            subscriber_id=subscriber_id,
            role="lead",
            text=text,
            mid=mid,
            created_at_ms=now_ms,
        )
    )
    has_media = _MEDIA.match(text) is not None or _CARD.match(text) is not None
    if has_media or lead.status == "paused":
        lead.needs_human = True  # a photo or voice note (we can't see it), or the bot is paused
    await db.commit()
    await publish_inbox_event(
        project.id,
        subscriber_id,
        "message.created",
        {"role": "lead", "text": text, "created_at_ms": now_ms},
    )
    if reopened:
        await publish_status(lead)
    if ticket_changed is not None:
        await ticket_svc.publish(ticket_changed)
    if has_media or lead.status != "active" or meta.get("wa_known"):
        return None

    from app.services.chatbot_rules import apply_chatbot_rules

    skip_ai = False
    if prior is None:
        first = await apply_chatbot_rules(
            db, project, lead, trigger="first_message", text=text, now_ms=now_ms
        )
        skip_ai = bool(first.get("skip_ai"))
    kw = await apply_chatbot_rules(
        db, project, lead, trigger="message_contains", text=text, now_ms=now_ms
    )
    if skip_ai or kw.get("skip_ai"):
        return None
    return lead, text
