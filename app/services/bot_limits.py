"""How often the bot answers one person, so a spammer (or another bot) can't keep it busy.

One incoming message that gets an answer counts once, however many messages the answer has. At
the limit the bot stays quiet, the chat is marked "Needs reply" and the team is told why. The
person can always keep writing. A project changes the numbers on each channel's card.
"""

import time
import uuid
from ipaddress import ip_address
from typing import Any, NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import get_redis, publish_inbox_event
from app.models.lead import Lead
from app.models.project import Project
from app.services.conversations import keep_notes, lock_lead
from app.services.photo_limits import person_of_chat

HOUR = 3600
DAY = 86_400


class Limit(NamedTuple):
    default: int
    most: int


LIMITS = {
    # The website has no setting: only a script writes this much, and it would use up the free
    # AI for everyone else.
    "web_person_hour": Limit(100, 100),
    "whatsapp_person_hour": Limit(15, 100),
    "instagram_person_hour": Limit(20, 100),
    # Automatic Instagram messages from the whole account; the server's own maximum is the top.
    "instagram_hour": Limit(250, 250),
    # Low on purpose: two mailboxes answering each other automatically would never stop.
    "email_person_hour": Limit(5, 30),
    "email_day": Limit(200, 2000),
}
OTHER_CHANNELS = Limit(15, 100)
# Someone who clears their browser is a new person, but not a new connection. Many customers can
# share one (an office, a mobile network), so it gets this many people's worth.
PEOPLE_PER_CONNECTION = 10


def bounds(name: str) -> Limit:
    if name == "instagram_hour":
        most = max(1, get_settings().HOURLY_DM_LIMIT)
        return Limit(most, most)
    return LIMITS[name]


def limit(project: Project, name: str) -> int:
    default, most = bounds(name)
    value = (project.limits or {}).get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        return default
    return max(1, min(most, value))


def person_limit(project: Project, channel: str) -> int:
    name = f"{channel}_person_hour"
    return limit(project, name) if name in LIMITS else OTHER_CHANNELS.default


def _address(lead: Lead) -> str:
    return (lead.email or lead.subscriber_id.removeprefix("email:")).strip().lower()


def _who(lead: Lead) -> str:
    # A website visitor is the same person in every chat they start.
    return person_of_chat(lead) if lead.channel == "web" else lead.subscriber_id


def _count_key(project_id: int, lead: Lead) -> str:
    if lead.channel == "email":
        return _email_key(project_id, _address(lead))
    return f"instaflow:{project_id}:botcap:used:{lead.channel}:{_who(lead)}"


def _connection_key(project_id: int, lead: Lead) -> str:
    ip = (lead.metadata_json or {}).get("ip") if lead.channel == "web" else None
    try:
        if not ip or not ip_address(ip).is_global:
            return ""  # our own proxy or a test: not one person's connection
    except ValueError:
        return ""
    return f"instaflow:{project_id}:botcap:connection:{ip}"


def _told_key(project_id: int, lead: Lead) -> str:
    return f"instaflow:{project_id}:botcap:told:{lead.channel}:{_who(lead)}"


def _reached_key(project_id: int, channel: str) -> str:
    return f"instaflow:{project_id}:botcap:reached:{channel}"


def _email_key(project_id: int, address: str = "") -> str:
    return f"instaflow:email:bot:{project_id}" + (f":{address}" if address else "")


async def _take(key: str, most: int, seconds: int) -> bool:
    """Counted first and checked after, so messages at the same moment can't slip through."""
    r = get_redis()
    count = int(await r.incr(key))
    if count <= 1 or int(await r.ttl(key)) < 0:
        await r.expire(key, seconds)
    if count > most:
        await r.decr(key)
        return False
    return True


async def _count(key: str) -> int:
    return max(0, int(await get_redis().get(key) or 0))


_COUNTED = "_bot_answer_counted"  # only on the object of this request or job, never saved


async def take(project: Project, lead: Lead, *, midway: bool = False) -> bool:
    """May the bot answer this message? One message counts once, whatever answers it. Emails are
    only looked at here and counted when they are sent (`take_email`).

    `midway`: they are answering the bot's own question or asking for a ticket. That may go on
    to twice the limit, so nobody is cut off in the middle of a form."""
    if lead.channel == "email":
        return await _full(project, lead) is None
    if lead.last_inbound_at and getattr(lead, _COUNTED, None) == lead.last_inbound_at:
        return True  # a rule and the bot, say, both looked at this message
    usual = person_limit(project, lead.channel)
    key = _count_key(project.id, lead)
    if not await _take(key, usual * (2 if midway else 1), HOUR):
        return False
    connection = _connection_key(project.id, lead)
    if connection and not await _take(connection, usual * PEOPLE_PER_CONNECTION, HOUR):
        await get_redis().decr(key)
        return False
    setattr(lead, _COUNTED, lead.last_inbound_at)
    return True


async def take_email(project: Project, address: str) -> bool:
    """Count one automatic email to this address; False at the hourly or the mailbox's limit."""
    key = _email_key(project.id, address.removeprefix("email:").strip().lower())
    if not await _take(key, limit(project, "email_person_hour"), HOUR):
        return False
    if await _take(_email_key(project.id), limit(project, "email_day"), DAY):
        return True
    await get_redis().decr(key)
    return False


async def _full(project: Project, lead: Lead) -> tuple[str, str, int, int] | None:
    """(why, key, used, limit) when the bot would not answer the next message."""
    checks = [("person", _count_key(project.id, lead), person_limit(project, lead.channel))]
    if lead.channel == "email":
        checks.append(("mailbox", _email_key(project.id), limit(project, "email_day")))
    if connection := _connection_key(project.id, lead):
        most = person_limit(project, "web") * PEOPLE_PER_CONNECTION
        checks.append(("connection", connection, most))
    for why, key, most in checks:
        used = await _count(key)
        if used >= most:
            return why, key, used, most
    return None


async def state(project: Project, lead: Lead) -> dict[str, Any] | None:
    """For the team: the bot stopped in this chat, and when it answers again."""
    if not await get_redis().exists(_told_key(project.id, lead)):
        return None
    full = await _full(project, lead)
    if full is None:
        return None  # an hour has passed, or the limit was raised
    why, key, used, most = full
    left = int(await get_redis().ttl(key))
    return {"used": used, "limit": most, "resets_in_s": max(0, left), "why": why}


async def let_it_answer(project: Project, lead: Lead) -> None:
    """A teammate wants the bot to go on with this person: count from zero."""
    await get_redis().delete(_count_key(project.id, lead), _told_key(project.id, lead))
    await publish_inbox_event(project.id, lead.subscriber_id, "lead.updated", {})


async def reached(db: AsyncSession, project: Project, lead: Lead, now_ms: int) -> None:
    """The bot stays quiet: a person's turn. Once an hour the team sees why and the customer is
    told who answers (not by email, which could start two mailboxes answering each other)."""
    from app.services.bot.respond import deliver_bot_message, person_owes_reply

    handed_over = lead.needs_human
    await person_owes_reply(db, project, lead)
    full = await _full(project, lead)
    if full is None:
        return
    why, key, _, most = full
    left = int(await get_redis().ttl(key))
    first = await get_redis().set(
        _told_key(project.id, lead), "1", nx=True, ex=left if left > 0 else HOUR
    )
    if not first:
        return
    r, seen = get_redis(), _reached_key(project.id, lead.channel)
    await r.zadd(seen, {f"{now_ms}:{uuid.uuid4().hex[:8]}": now_ms})
    await r.expire(seen, DAY)
    if why == "mailbox":
        text = f"The bot stopped: the mailbox reached its {most} automatic emails for today"
    elif why == "connection":
        text = f"The bot stopped here: {most} answers in an hour went to this person's connection"
    else:
        what = "emails" if lead.channel == "email" else "answers"
        text = f"The bot stopped here: it reached its limit of {most} {what} an hour"
    await lock_lead(db, lead)
    meta = dict(lead.metadata_json or {})
    note = {
        "id": uuid.uuid4().hex[:12],
        "kind": "system",
        "author": "Bot",
        "author_username": "",
        "text": text,
        "created_at_ms": now_ms,
    }
    meta["notes"] = keep_notes([note, *(meta.get("notes") or [])])
    lead.metadata_json = meta
    await db.commit()
    await publish_inbox_event(project.id, lead.subscriber_id, "lead.updated", {"needs_human": True})
    if lead.channel == "email":
        return
    from app.services.bot.ticket_flow import handoff_reply

    already = handed_over or lead.channel in ("web", "instagram")
    line, buttons = await handoff_reply(db, project, lead, now_ms, already)
    if line:
        await deliver_bot_message(db, project, lead, line, now_ms, sources=buttons)


async def reached_lately(project_id: int, channel: str) -> int:
    """How often people reached the limit in the last 24 hours."""
    since = int(time.time() * 1000) - DAY * 1000
    return int(await get_redis().zcount(_reached_key(project_id, channel), since, "+inf"))


async def emails_sent(project_id: int) -> int:
    return await _count(_email_key(project_id))
