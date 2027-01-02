"""Support tickets: create, move through statuses, follow customer and teammate activity.

A ticket is one customer problem in a chat, shown everywhere as #TKT-<id>:

    open ──"waiting on customer"──▶ pending ──customer replies──▶ open
    open ──"mark resolved" (teammates only)──▶ resolved ──3 days, no reply──▶ closed
    resolved ──customer replies within 3 days──▶ open (reopened)

A chat has at most one active (open or pending) ticket. Every ticket promises a reply within
24 hours. "Team live" (someone has the Inbox open, inside working hours) decides whether the
chatbot hands a visitor to live chat or offers to raise a ticket.
"""

import json
import re
import statistics
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis, publish_inbox_event
from app.models.inbox_team import InboxTeam
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.models.ticket import Ticket, TicketEvent
from app.services import custom_fields as cf
from app.services import zones
from app.services.conversations import CLOSED, apply_status, lock_lead, publish_status
from app.services.conversations import OPEN as CONVO_OPEN

OPEN = "open"
PENDING = "pending"
RESOLVED = "resolved"
CLOSED_TICKET = "closed"
STATUSES = (OPEN, PENDING, RESOLVED, CLOSED_TICKET)
ACTIVE = (OPEN, PENDING)
CATEGORIES = ("refund", "delivery", "payment", "product issue", "account", "other")

HOUR_MS = 60 * 60 * 1000
DAY_MS = 24 * HOUR_MS
REPLY_WITHIN_HOURS = 24
AUTO_CLOSE_DAYS = 3

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?\d{10,15}$")

DEFAULT_SETTINGS: dict[str, Any] = {
    "hours_enabled": False,  # off: the team counts as live whenever someone has the Inbox open
    "days": [0, 1, 2, 3, 4, 5],  # Monday = 0
    "start": "10:00",
    "end": "19:00",
    "tz_offset_minutes": 330,  # IST
    "reply_target_min": 15,  # 0 turns the chat reply clock off
    "auto_assign": False,  # round-robin waiting chats to teammates with the Inbox open
    "overdue_alert": False,  # bell + push when a chat passes the reply target
}


def display_id(ticket: Ticket) -> str:
    return f"TKT-{ticket.id}"


def now_ms() -> int:
    return int(time.time() * 1000)


# --- settings and "team live" ------------------------------------------------------------

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def ticket_settings(project: Project) -> dict[str, Any]:
    return {**DEFAULT_SETTINGS, **(project.ticket_settings or {})}


def clean_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate ticket settings sent from the dashboard; raises ValueError with a message."""
    out = dict(DEFAULT_SETTINGS)
    out["hours_enabled"] = bool(raw.get("hours_enabled", False))
    days = raw.get("days", DEFAULT_SETTINGS["days"])
    if not isinstance(days, list) or not all(
        type(d) is int and 0 <= d <= 6 for d in days
    ):
        raise ValueError("Working days must be numbers from 0 (Monday) to 6 (Sunday).")
    out["days"] = sorted(set(days))
    if out["hours_enabled"] and not days:
        raise ValueError("Pick at least one working day.")
    for key in ("start", "end"):
        value = str(raw.get(key, DEFAULT_SETTINGS[key]))
        if not _TIME_RE.match(value):
            raise ValueError("Working hours must look like 10:00.")
        out[key] = value
    if out["start"] >= out["end"]:
        raise ValueError("Working hours must end after they start.")
    offset = raw.get("tz_offset_minutes", DEFAULT_SETTINGS["tz_offset_minutes"])
    if type(offset) is not int or not -720 <= offset <= 840:
        raise ValueError("Unknown time zone.")
    out["tz_offset_minutes"] = offset
    target = raw.get("reply_target_min", DEFAULT_SETTINGS["reply_target_min"])
    if type(target) is not int or not 0 <= target <= 1440:
        raise ValueError("Reply target must be between 0 and 1440 minutes.")
    out["reply_target_min"] = target
    out["auto_assign"] = bool(raw.get("auto_assign", False))
    out["overdue_alert"] = bool(raw.get("overdue_alert", False))
    return out


def within_working_hours(project: Project, at_ms: int) -> bool:
    s = ticket_settings(project)
    if not s["hours_enabled"]:
        return True
    local = zones.local(s["tz_offset_minutes"], at_ms)
    if local.weekday() not in s["days"]:
        return False
    return bool(s["start"] <= local.strftime("%H:%M") < s["end"])


def next_open_ms(project: Project, at_ms: int) -> int | None:
    """When the team is back, if it is outside working hours now (None: open, or no hours set)."""
    s = ticket_settings(project)
    if within_working_hours(project, at_ms):
        return None
    zone = s["tz_offset_minutes"]
    hour, minute = (int(x) for x in s["start"].split(":"))
    local = zones.local(zone, at_ms)
    for ahead in range(8):  # the same weekday again is a week away
        opens = (local + timedelta(days=ahead)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if opens > local and opens.weekday() in s["days"]:
            return zones.moment_ms(zone, opens)
    return None


def working_ms_between(project: Project, start_ms: int, end_ms: int) -> int:
    """Time between two moments that falls inside working hours (all of it if hours are off).

    The chat reply clock uses this, so a message sent at night doesn't count as hours of waiting.
    """
    if end_ms <= start_ms:
        return 0
    s = ticket_settings(project)
    if not s["hours_enabled"]:
        return end_ms - start_ms
    zone = s["tz_offset_minutes"]
    sh, sm = (int(x) for x in s["start"].split(":"))
    eh, em = (int(x) for x in s["end"].split(":"))
    day = zones.local(zone, start_ms).replace(hour=0, minute=0, second=0, microsecond=0)
    last = zones.local(zone, end_ms)
    total = 0
    for _ in range(400):  # a chat waiting over a year is not worth counting precisely
        if day > last:
            break
        if day.weekday() in s["days"]:
            open_ms = zones.moment_ms(zone, day.replace(hour=sh, minute=sm))
            close_ms = zones.moment_ms(zone, day.replace(hour=eh, minute=em))
            total += max(0, min(close_ms, end_ms) - max(open_ms, start_ms))
        day += timedelta(days=1)
    return total


def _presence_key(project_id: int) -> str:
    return f"instaflow:{project_id}:presence"


PRESENCE_TTL_S = 90


async def mark_online(project_id: int, connection_id: str) -> None:
    """Called when a teammate's Inbox connects, then every 30s while it stays open."""
    expires = time.time() + PRESENCE_TTL_S
    await get_redis().zadd(_presence_key(project_id), {connection_id: expires})
    await get_redis().expire(_presence_key(project_id), PRESENCE_TTL_S * 2)


async def mark_offline(project_id: int, connection_id: str) -> None:
    await get_redis().zrem(_presence_key(project_id), connection_id)


async def team_online(project_id: int) -> bool:
    """Someone has the Inbox open and isn't set to Away."""
    r = get_redis()
    key = _presence_key(project_id)
    await r.zremrangebyscore(key, 0, time.time())
    members = [_text(m) for m in await r.zrange(key, 0, -1)]
    if not members:
        return False
    away = await away_usernames()
    return any("|" not in m or m.split("|", 1)[0] not in away for m in members)


# Teammates who switched themselves to Away (username -> since, in ms). One switch for every
# project: while away they get no new chats and don't count as "online" on the website.
AWAY_KEY = "instaflow:away"


def _text(v: object) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def away_usernames() -> dict[str, int]:
    raw = await get_redis().hgetall(AWAY_KEY)
    out: dict[str, int] = {}
    for k, v in (raw or {}).items():
        try:
            out[_text(k)] = int(_text(v))
        except ValueError:
            out[_text(k)] = 0
    return out


async def set_away(username: str, away: bool) -> int | None:
    """Switch a teammate to Away (returns since when) or back to available (None)."""
    if not away:
        await get_redis().hdel(AWAY_KEY, username)
        return None
    since = int(time.time() * 1000)
    await get_redis().hset(AWAY_KEY, username, str(since))
    return since


async def team_live(project: Project, at_ms: int) -> bool:
    return within_working_hours(project, at_ms) and await team_online(project.id)


async def online_usernames(project_id: int) -> set[str]:
    """Usernames with the Inbox open right now and not set to Away (presence members are
    "username|connection")."""
    return await _usernames_in(_presence_key(project_id))


# Who has HelpAssist open on any page, in any project. Only the team sees this (Team page);
# website visitors and automatic assigning go by who has the Inbox open, above.
APP_OPEN_KEY = "instaflow:app_open"


async def mark_app_open(connection_id: str, seconds: int = PRESENCE_TTL_S) -> None:
    """Called when a teammate's app connects, then every 30s while it stays open."""
    await get_redis().zadd(APP_OPEN_KEY, {connection_id: time.time() + seconds})


async def mark_app_closed(connection_id: str) -> None:
    await get_redis().zrem(APP_OPEN_KEY, connection_id)


async def app_usernames() -> set[str]:
    """Usernames with HelpAssist open right now and not set to Away."""
    return await _usernames_in(APP_OPEN_KEY)


async def _usernames_in(key: str) -> set[str]:
    r = get_redis()
    await r.zremrangebyscore(key, 0, time.time())
    names: set[str] = set()
    for member in await r.zrange(key, 0, -1):
        text = member.decode() if isinstance(member, bytes) else str(member)
        if "|" in text:
            names.add(text.split("|", 1)[0])
    return names - set(await away_usernames()) if names else names


REPLY_TIME_WINDOW_MS = 7 * DAY_MS
REPLY_TIME_MAX_ROWS = 5000
REPLY_TIME_MIN_SAMPLES = 3
REPLY_TIME_CACHE_S = 600


def reply_time_label(minutes: float | None) -> str | None:
    """The "Typically replies in ..." wording for a typical (median) reply time."""
    if minutes is None:
        return None
    if minutes <= 5:
        return "replies in a few minutes"
    if minutes <= 60:
        return "replies in under an hour"
    if minutes <= 4 * 60:
        return "replies in a few hours"
    return "replies within a day"


async def typical_reply_minutes(db: AsyncSession, project_id: int, now_ms: int) -> float | None:
    """Median time from a customer's message to the next teammate reply, over the last 7 days.

    Bot answers don't count: only real people. Cached for 10 minutes per project.
    """
    r = get_redis()
    cache_key = f"instaflow:{project_id}:reply_minutes"
    cached = await r.get(cache_key)
    if cached is not None:
        value = json.loads(cached)
        return float(value) if value is not None else None
    rows = (
        await db.execute(
            select(Message.subscriber_id, Message.role, Message.created_at_ms)
            .where(
                Message.project_id == project_id,
                Message.role.in_(("lead", "agent")),
                Message.created_at_ms >= now_ms - REPLY_TIME_WINDOW_MS,
            )
            .order_by(Message.subscriber_id, Message.created_at_ms)
            .limit(REPLY_TIME_MAX_ROWS)
        )
    ).all()
    gaps: list[float] = []
    waiting_since: dict[str, int] = {}
    for subscriber_id, role, at_ms in rows:
        if role == "lead":
            waiting_since.setdefault(subscriber_id, at_ms)
        elif subscriber_id in waiting_since:
            gaps.append((at_ms - waiting_since.pop(subscriber_id)) / 60000)
    minutes = statistics.median(gaps) if len(gaps) >= REPLY_TIME_MIN_SAMPLES else None
    await r.set(cache_key, json.dumps(minutes), ex=REPLY_TIME_CACHE_S)
    return minutes


async def reply_time(db: AsyncSession, project_id: int, now_ms: int) -> str | None:
    return reply_time_label(await typical_reply_minutes(db, project_id, now_ms))


# --- contact details ------------------------------------------------------------------------


def clean_email(value: str | None) -> str | None:
    value = (value or "").strip().lower()
    return value if EMAIL_RE.match(value) and len(value) <= 256 else None


def clean_phone(value: str | None) -> str | None:
    value = re.sub(r"[\s\-().]", "", value or "")
    return value if PHONE_RE.match(value) else None


def clean_video_url(value: str | None) -> str | None:
    value = (value or "").strip()
    if value.startswith("https://") and len(value) <= 1000 and " " not in value:
        return value
    return None


def lead_phone(lead: Lead) -> str | None:
    return (lead.metadata_json or {}).get("phone") or None


# --- reading -------------------------------------------------------------------------------


async def active_ticket(db: AsyncSession, project_id: int, subscriber_id: str) -> Ticket | None:
    return await db.scalar(
        select(Ticket)
        .where(
            Ticket.project_id == project_id,
            Ticket.subscriber_id == subscriber_id,
            Ticket.status.in_(ACTIVE),
        )
        .order_by(Ticket.id.desc())
        .limit(1)
    )


def serialize(ticket: Ticket) -> dict[str, Any]:
    return {
        "id": ticket.id,
        "number": display_id(ticket),
        "subscriber_id": ticket.subscriber_id,
        "subject": ticket.subject,
        "category": ticket.category,
        "status": ticket.status,
        "assignee": ticket.assignee,
        "team_id": ticket.team_id,
        "source": ticket.source,
        "channel": ticket.channel,
        "contact_email": ticket.contact_email,
        "contact_phone": ticket.contact_phone,
        "video_url": ticket.video_url,
        "due_at_ms": ticket.due_at_ms,
        "first_response_at_ms": ticket.first_response_at_ms,
        "resolved_at_ms": ticket.resolved_at_ms,
        "closed_at_ms": ticket.closed_at_ms,
        "reopened_count": ticket.reopened_count,
        "rating": ticket.rating,
        "rating_comment": ticket.rating_comment,
        "previous_ticket_id": ticket.previous_ticket_id,
        "fields": dict(ticket.fields or {}),
        "created_at_ms": ticket.created_at_ms,
        "updated_at_ms": ticket.updated_at_ms,
    }


def public_view(ticket: Ticket) -> dict[str, Any]:
    """What the customer may see about their own ticket."""
    return {
        "number": display_id(ticket),
        "subject": ticket.subject,
        "status": ticket.status,
        "due_at_ms": ticket.due_at_ms,
        "created_at_ms": ticket.created_at_ms,
        "resolved_at_ms": ticket.resolved_at_ms,
        "rating": ticket.rating,
    }


def local_time(project: Project, at_ms: int) -> str:
    """A time as the customer reads it, in the project's time zone, e.g. "Fri 1:29 PM"."""
    local = zones.local(ticket_settings(project)["tz_offset_minutes"], at_ms)
    return local.strftime("%a %I:%M %p").replace(" 0", " ")


def parse_number(value: str) -> int | None:
    """'#TKT-10042', 'tkt 10042' or '10042' -> 10042."""
    match = re.search(r"(\d{1,9})", value or "")
    return int(match.group(1)) if match else None


async def visitor_ticket(
    db: AsyncSession, project_id: int, subscriber_id: str, number: str
) -> Ticket | None:
    """A ticket by its number, only if it belongs to this chat."""
    ticket_id = parse_number(number)
    if ticket_id is None:
        return None
    return await db.scalar(
        select(Ticket).where(
            Ticket.id == ticket_id,
            Ticket.project_id == project_id,
            Ticket.subscriber_id == subscriber_id,
        )
    )


def can_reopen(ticket: Ticket, at_ms: int) -> bool:
    return (
        ticket.status == RESOLVED
        and ticket.resolved_at_ms is not None
        and at_ms - ticket.resolved_at_ms < AUTO_CLOSE_DAYS * DAY_MS
    )


# --- changing ------------------------------------------------------------------------------


def _event(ticket: Ticket, kind: str, actor: str, at_ms: int, **data: Any) -> TicketEvent:
    return TicketEvent(ticket_id=ticket.id, kind=kind, actor=actor, data=data, created_at_ms=at_ms)


async def publish(ticket: Ticket) -> None:
    await publish_inbox_event(
        ticket.project_id, ticket.subscriber_id, "ticket.updated", serialize(ticket)
    )


class TicketGone(Exception):
    """Someone deleted the ticket a moment ago."""


async def lock_ticket(db: AsyncSession, ticket: Ticket, *, contact: bool = False) -> Lead | None:
    """Reload the ticket and hold it until the next commit, so that two people changing it at
    once take turns. With `contact` its chat is held too (always first, or two changes could
    wait for each other forever) and returned: opening a ticket must not race another one."""
    await db.flush()
    lead = None
    if contact:
        lead = await db.scalar(
            select(Lead)
            .where(
                Lead.project_id == ticket.project_id, Lead.subscriber_id == ticket.subscriber_id
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    found = await db.scalar(
        select(Ticket)
        .where(Ticket.id == ticket.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if found is None:
        raise TicketGone(display_id(ticket))
    return lead


class TicketExists(Exception):
    def __init__(self, ticket: Ticket) -> None:
        super().__init__(display_id(ticket))
        self.ticket = ticket


async def create_ticket(
    db: AsyncSession,
    project: Project,
    lead: Lead,
    *,
    subject: str,
    source: str,
    actor: str,
    at_ms: int,
    category: str = "other",
    email: str | None = None,
    phone: str | None = None,
    video_url: str | None = None,
) -> Ticket:
    """Open a ticket for this chat. Raises TicketExists if it already has an active one."""
    await lock_lead(db, lead)  # a customer and a teammate may open one at the same moment
    existing = await active_ticket(db, project.id, lead.subscriber_id)
    if existing is not None:
        raise TicketExists(existing)
    previous = await db.scalar(
        select(Ticket.id)
        .where(Ticket.project_id == project.id, Ticket.subscriber_id == lead.subscriber_id)
        .order_by(Ticket.id.desc())
        .limit(1)
    )
    email = email or lead.email
    phone = phone or lead_phone(lead)
    chat_team = (lead.metadata_json or {}).get("team_id")
    ticket = Ticket(
        team_id=chat_team if isinstance(chat_team, int) else None,
        project_id=project.id,
        subscriber_id=lead.subscriber_id,
        subject=" ".join(subject.split())[:300] or "Support request",
        category=category if category in CATEGORIES else "other",
        status=OPEN,
        assignee=(lead.metadata_json or {}).get("assigned_to"),
        source=source,
        channel=lead.channel,
        contact_email=email,
        contact_phone=phone,
        video_url=video_url,
        due_at_ms=at_ms + REPLY_WITHIN_HOURS * HOUR_MS,
        previous_ticket_id=previous,
        created_at_ms=at_ms,
        updated_at_ms=at_ms,
    )
    db.add(ticket)
    # Remember the contact details on the contact, so nobody asks again.
    if email and not lead.email:
        lead.email = email
    if phone and not lead_phone(lead):
        lead.metadata_json = {**(lead.metadata_json or {}), "phone": phone}
    lead.needs_human = True
    await db.flush()
    db.add(_event(ticket, "created", actor, at_ms, source=source))
    await db.commit()
    await publish(ticket)
    await _notify_new_ticket(db, ticket, _username(actor))
    return ticket


async def _notify_new_ticket(db: AsyncSession, ticket: Ticket, skip: str | None) -> None:
    await _ring(db, ticket, f"New ticket #{display_id(ticket)}", skip)
    await db.commit()


async def _ring(db: AsyncSession, ticket: Ticket, news: str, skip: str | None = None) -> None:
    """A saved bell for the ticket's team and the person whose chat it is (caller commits). With
    neither (or when nobody there can open the project any more), for the admins and the
    project's managers, so a ticket raised while everyone was away is still seen."""
    from app.services.notifications import add_notifications, project_leads, project_usernames

    here = set(await project_usernames(db, ticket.project_id))
    team = await db.get(InboxTeam, ticket.team_id) if ticket.team_id is not None else None
    members = [m for m in (team.members or []) if m in here] if team else []
    told: list[tuple[list[str], str]] = []
    if team and members:
        told.append((members, f"{news} for {team.name}"))
    if ticket.assignee in here and ticket.assignee not in members:
        told.append(([ticket.assignee], f"{news} in your chat"))
    if not told:
        told.append((await project_leads(db, ticket.project_id), news))
    for names, title in told:
        await add_notifications(
            db,
            ticket.project_id,
            [n for n in names if n != skip],
            "ticket",
            ticket.subscriber_id,
            title,
            ticket.subject,
        )


def _username(actor: str) -> str | None:
    """"agent:priya" -> "priya"; the bot and customers have no username."""
    return actor.split(":", 1)[1] if actor.startswith("agent:") else None


async def notify_ticket_team(
    db: AsyncSession, ticket: Ticket, team_id: int, title: str, skip: str | None = None
) -> None:
    """A bell for everyone in the team (except `skip`). `title` may use {number} and {team}."""
    from app.services.notifications import add_notifications

    team = await db.scalar(
        select(InboxTeam).where(InboxTeam.id == team_id, InboxTeam.project_id == ticket.project_id)
    )
    members = [m for m in (team.members or []) if m != skip] if team else []
    if not team or not members:
        return
    await add_notifications(
        db,
        ticket.project_id,
        members,
        "ticket",
        ticket.subscriber_id,
        title.format(number=f"#{display_id(ticket)}", team=team.name),
        ticket.subject,
    )
    await db.commit()


async def follow_chat_team(
    db: AsyncSession, project_id: int, subscriber_id: str, team_id: int | None, actor: str,
    at_ms: int,
) -> Ticket | None:
    """The chat moved to another team: its active ticket goes with it (caller commits)."""
    ticket = await active_ticket(db, project_id, subscriber_id)
    if ticket is None or ticket.team_id == team_id:
        return None
    db.add(_event(ticket, "team", actor, at_ms, old=ticket.team_id, new=team_id))
    ticket.team_id = team_id
    ticket.updated_at_ms = at_ms
    return ticket


async def set_status(
    db: AsyncSession, ticket: Ticket, status: str, actor: str, at_ms: int
) -> str | None:
    """Teammate (or cron) moves a ticket. Resolving closes the conversation too.

    Returns the status before, or None when it already was so: then somebody else was first
    and the customer has heard about it."""
    if status not in STATUSES:
        raise ValueError("Unknown status")
    lead = await lock_ticket(db, ticket, contact=True)
    if status == ticket.status:
        await db.commit()
        return None
    if status in ACTIVE and ticket.status not in ACTIVE:
        other = await active_ticket(db, ticket.project_id, ticket.subscriber_id)
        if other is not None and other.id != ticket.id:
            raise TicketExists(other)
    previous = ticket.status
    ticket.status = status
    ticket.updated_at_ms = at_ms
    if status == RESOLVED:
        ticket.resolved_at_ms = at_ms
    elif status == CLOSED_TICKET:
        ticket.closed_at_ms = at_ms
    else:
        ticket.resolved_at_ms = None
        ticket.closed_at_ms = None
    kept: dict[str, Any] = {}
    # A customer's own reopening went through mark_reopened already.
    if status in ACTIVE and previous not in ACTIVE and actor != "customer":
        kept = _promise_again(ticket, at_ms)
    db.add(_event(ticket, "status", actor, at_ms, old=previous, new=status, **kept))
    closes_chat = status == RESOLVED and lead is not None and lead.conversation_status != CLOSED
    reopens_chat = (
        status in ACTIVE
        and previous not in ACTIVE
        and lead is not None
        and lead.conversation_status == CLOSED
    )
    if closes_chat and lead is not None:
        apply_status(lead, CLOSED, at_ms)
    elif reopens_chat and lead is not None:
        apply_status(lead, CONVO_OPEN, at_ms)
    await db.commit()
    await publish(ticket)
    if (closes_chat or reopens_chat) and lead is not None:
        await publish_status(lead)
    return previous


async def update_fields(
    db: AsyncSession,
    ticket: Ticket,
    actor: str,
    at_ms: int,
    *,
    assignee: str | None = None,
    assignee_set: bool = False,
    category: str | None = None,
    team_id: int | None = None,
    team_set: bool = False,
    values: dict[str, Any] | None = None,
    definitions: list[dict[str, Any]] | None = None,
) -> None:
    """`values` are custom fields to fill in; the ones not named stay as they are."""
    if category is not None and category not in CATEGORIES:
        raise ValueError("Unknown category")
    await lock_ticket(db, ticket)
    if values:
        ticket.fields = cf.set_values(ticket.fields, definitions or [], values)
    if team_set and team_id != ticket.team_id:
        db.add(_event(ticket, "team", actor, at_ms, old=ticket.team_id, new=team_id))
        ticket.team_id = team_id
    if assignee_set and assignee != ticket.assignee:
        db.add(_event(ticket, "assigned", actor, at_ms, old=ticket.assignee, new=assignee))
        ticket.assignee = assignee
    if category is not None and category != ticket.category:
        db.add(_event(ticket, "category", actor, at_ms, old=ticket.category, new=category))
        ticket.category = category
    ticket.updated_at_ms = at_ms
    await db.commit()
    await publish(ticket)


async def add_note(db: AsyncSession, ticket: Ticket, actor: str, text: str, at_ms: int) -> None:
    await lock_ticket(db, ticket)
    db.add(_event(ticket, "note", actor, at_ms, text=text[:2000]))
    ticket.updated_at_ms = at_ms
    await db.commit()
    await publish(ticket)


async def on_customer_message(
    db: AsyncSession, project_id: int, subscriber_id: str, at_ms: int
) -> Ticket | None:
    """A customer wrote: waiting tickets come back to Open, recently resolved ones reopen.

    Changes are left in the session for the caller to commit; returns the changed ticket.
    """
    # The active one first: it isn't always the newest (a teammate can reopen an older ticket),
    # and reopening another beside it would give the chat two.
    ticket = await db.scalar(
        select(Ticket)
        .where(Ticket.project_id == project_id, Ticket.subscriber_id == subscriber_id)
        .order_by(case((Ticket.status.in_(ACTIVE), 0), else_=1), Ticket.id.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ticket is None:
        return None
    if ticket.status == PENDING:
        db.add(_event(ticket, "status", "customer", at_ms, old=PENDING, new=OPEN))
    elif ticket.status == RESOLVED:
        await mark_reopened(db, ticket, "customer", at_ms)
    else:
        return None
    ticket.status = OPEN
    ticket.updated_at_ms = at_ms
    return ticket


def _promise_again(ticket: Ticket, at_ms: int) -> dict[str, Any]:
    """A finished ticket comes back: the 24-hour reply promise starts again. Returns the reply it
    had (or None), to keep in its history: the ticket itself only knows the latest promise."""
    before = ticket.first_response_at_ms
    ticket.first_response_at_ms = None
    ticket.due_at_ms = at_ms + REPLY_WITHIN_HOURS * HOUR_MS
    return {"first_reply_at_ms": before}


async def mark_reopened(db: AsyncSession, ticket: Ticket, actor: str, at_ms: int) -> None:
    """A resolved ticket comes back: the 24-hour reply promise starts again, and the people it
    belongs to hear about it (caller commits)."""
    ticket.reopened_count += 1
    ticket.resolved_at_ms = None
    db.add(_event(ticket, "reopened", actor, at_ms, **_promise_again(ticket, at_ms)))
    with db.no_autoflush:  # the caller is still changing the chat (see add_notifications)
        await _ring(db, ticket, f"Ticket #{display_id(ticket)} reopened")


async def set_rating(
    db: AsyncSession, ticket: Ticket, rating: int, comment: str | None, at_ms: int
) -> None:
    await lock_ticket(db, ticket)
    ticket.rating = rating
    ticket.rating_comment = (comment or "").strip()[:1000] or None
    ticket.updated_at_ms = at_ms
    db.add(_event(ticket, "rated", "customer", at_ms, rating=rating))
    await db.commit()
    await publish(ticket)


async def on_agent_reply(
    db: AsyncSession, project_id: int, subscriber_id: str, at_ms: int
) -> Ticket | None:
    """A teammate replied in the chat: record the ticket's first response (caller commits)."""
    ticket = await active_ticket(db, project_id, subscriber_id)
    if ticket is None or ticket.first_response_at_ms is not None:
        return None
    ticket.first_response_at_ms = at_ms
    ticket.updated_at_ms = at_ms
    return ticket


async def close_resolved(db: AsyncSession, at_ms: int) -> int:
    """Cron: close tickets resolved more than AUTO_CLOSE_DAYS ago. Returns how many."""
    due = list(
        (
            await db.scalars(
                select(Ticket).where(
                    Ticket.status == RESOLVED,
                    Ticket.resolved_at_ms.is_not(None),
                    Ticket.resolved_at_ms <= at_ms - AUTO_CLOSE_DAYS * DAY_MS,
                )
            )
        ).all()
    )
    closed = 0
    for ticket in due:
        resolved_at = ticket.resolved_at_ms
        try:
            await lock_ticket(db, ticket, contact=True)
        except TicketGone:
            continue
        if ticket.status == RESOLVED and ticket.resolved_at_ms == resolved_at:
            await set_status(db, ticket, CLOSED_TICKET, "system", at_ms)
            closed += 1
        else:
            await db.commit()  # the customer reopened it just now
    return closed
