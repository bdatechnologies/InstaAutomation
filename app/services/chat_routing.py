"""Round-robin auto-assignment and overdue alerts for Inbox chats (both opt-in per project).

A cron runs this every minute. It only looks at chats where a customer is waiting for a
person (see `waiting_since`), so it covers every way a chat reaches the team: the bot handing
over, the bot being paused or switched off, a photo the bot can't read, and so on.
"""

import logging
import os
import time
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import desc, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis, publish_inbox_event
from app.models.inbox_team import InboxTeam
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services.bot.respond import BOT_PAUSE_MS
from app.services.chat_access import team_only_scopes
from app.services.conversations import BLOCKED, OPEN, lock_lead
from app.services.notifications import add_notifications, contact_name, project_usernames
from app.services.tickets import (
    away_usernames,
    online_usernames,
    ticket_settings,
    within_working_hours,
    working_ms_between,
)

logger = logging.getLogger(__name__)

MAX_CHATS_PER_RUN = 500
# The worker stops a job after 60 s, and its phone alerts go out last: the rest waits a minute.
MAX_SECONDS_PER_RUN = 30


def bot_paused_until(lead: Lead, now_ms: int) -> int | None:
    """When the bot resumes after a teammate's reply, or None if it isn't paused."""
    if not lead.bot_paused_at:
        return None
    until = lead.bot_paused_at + BOT_PAUSE_MS
    return until if until > now_ms else None


async def waiting_since(db: AsyncSession, project: Project, lead: Lead, now_ms: int) -> int | None:
    """When the customer started waiting for a person, or None if nobody owes them a reply.

    While the chatbot is handling a chat nobody is waiting. Once it hands over (or is
    paused), the clock starts at the customer's first message after the team's
    last reply.
    """
    if lead.conversation_status != OPEN or lead.status == BLOCKED:
        return None
    bot_handling = bot_paused_until(lead, now_ms) is None
    if bot_handling and not lead.needs_human:
        return None
    rows = (
        await db.execute(
            select(Message.role, Message.created_at_ms)
            .where(Message.project_id == project.id, Message.subscriber_id == lead.subscriber_id)
            .order_by(desc(Message.id))
            .limit(40)
        )
    ).all()
    since: int | None = None
    for role, at in rows:
        if role == "agent":
            break
        if role == "lead":
            since = at
    return since


async def waiting_since_many(
    db: AsyncSession, project: Project, leads: list[Lead], now_ms: int
) -> dict[str, int]:
    """`waiting_since` for many chats in three queries, for the Inbox list.

    Returns only the chats where a customer is waiting (subscriber_id -> since).
    """
    candidates = []
    for lead in leads:
        if lead.conversation_status != OPEN or lead.status == BLOCKED:
            continue
        bot_handling = bot_paused_until(lead, now_ms) is None
        if bot_handling and not lead.needs_human:
            continue
        candidates.append(lead.subscriber_id)
    if not candidates:
        return {}
    if db.get_bind().dialect.name == "postgresql":
        rows = (
            await db.execute(
                text(
                    """
                    SELECT c.subscriber_id, w.since_ms
                    FROM unnest(CAST(:subs AS text[])) AS c(subscriber_id)
                    CROSS JOIN LATERAL (
                        SELECT min(m.created_at_ms) AS since_ms
                        FROM messages m
                        WHERE m.project_id = :pid
                          AND m.subscriber_id = c.subscriber_id
                          AND m.role = 'lead'
                          AND m.id > COALESCE((
                              SELECT a.id FROM messages a
                              WHERE a.project_id = :pid
                                AND a.subscriber_id = c.subscriber_id
                                AND a.role = 'agent'
                              ORDER BY a.id DESC
                              LIMIT 1
                          ), 0)
                    ) w
                    WHERE w.since_ms IS NOT NULL
                    """
                ),
                {"pid": project.id, "subs": candidates},
            )
        ).all()
        return {str(sub): int(at) for sub, at in rows if at is not None}
    last_agent = dict(
        (
            await db.execute(
                select(Message.subscriber_id, func.max(Message.id))
                .where(
                    Message.project_id == project.id,
                    Message.subscriber_id.in_(candidates),
                    Message.role == "agent",
                )
                .group_by(Message.subscriber_id)
            )
        ).all()
    )
    out: dict[str, int] = {}
    rows = (
        await db.execute(
            select(Message.subscriber_id, Message.id, Message.created_at_ms).where(
                Message.project_id == project.id,
                Message.subscriber_id.in_(candidates),
                Message.role == "lead",
            )
        )
    ).all()
    for sub, msg_id, at in rows:
        if msg_id <= (last_agent.get(sub) or 0):
            continue
        if sub not in out or at < out[sub]:
            out[sub] = at
    return out


def _rr_key(project_id: int) -> str:
    return f"instaflow:{project_id}:rr-last"


async def next_assignee(project: Project, candidates: list[str]) -> str | None:
    """The next teammate in turn (alphabetical rotation, remembered per project)."""
    if not candidates:
        return None
    ordered = sorted(candidates, key=str.lower)
    r = get_redis()
    last = await r.get(_rr_key(project.id))
    last = last.decode() if isinstance(last, bytes) else last
    pick = next((u for u in ordered if last is None or u.lower() > str(last).lower()), ordered[0])
    await r.set(_rr_key(project.id), pick)
    return pick


async def _push(
    project: Project, subscriber_id: str, usernames: list[str], title: str, body: str
) -> None:
    if os.getenv("PYTEST_CURRENT_TEST") or not usernames:
        return
    from app.models.push import PushSubscription
    from app.services.push import deliver_to_subs, visible_subs

    try:
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            subs = list(
                (
                    await db.scalars(
                        select(PushSubscription).where(PushSubscription.username.in_(usernames))
                    )
                ).all()
            )
            subs = await visible_subs(db, project.id, subscriber_id, subs)
            if subs:
                url = "/inbox?" + urlencode({"project_id": str(project.id), "sub": subscriber_id})
                await deliver_to_subs(db, subs, title, body, f"ha-route-{subscriber_id}", url)
    except Exception as exc:
        logger.debug("Routing push skipped: %s", exc)


async def route_project(db: AsyncSession, project: Project, now_ms: int) -> dict[str, int]:
    settings = ticket_settings(project)
    auto_assign = bool(settings.get("auto_assign"))
    target = int(settings.get("reply_target_min") or 0)
    overdue_alert = bool(settings.get("overdue_alert")) and target > 0
    done = {"assigned": 0, "alerted": 0}
    if not (auto_assign or overdue_alert):
        return done

    team = await project_usernames(db, project.id)
    online = await online_usernames(project.id) if auto_assign else set()  # Away left out
    away = set(await away_usernames()) if auto_assign else set()
    # Hand chats only to teammates with the Inbox open (and only in working hours).
    candidates = (
        [u for u in team if u in online] if within_working_hours(project, now_ms) else []
    )
    # A chat given to a team only goes to (and only alerts) that team's members.
    team_members = {
        t.id: [u for u in team if u in set(t.members or [])]
        for t in (
            await db.scalars(select(InboxTeam).where(InboxTeam.project_id == project.id))
        ).all()
    }
    # Every chat that may be waiting for a person: thousands of older open ones, where the bot
    # answered, must not stand in the way of the customer who is waiting now.
    leads = list(
        (
            await db.scalars(
                select(Lead)
                .where(
                    Lead.project_id == project.id,
                    Lead.conversation_status == OPEN,
                    Lead.status != BLOCKED,
                    or_(Lead.needs_human.is_(True), Lead.bot_paused_at > now_ms - BOT_PAUSE_MS),
                )
                .order_by(Lead.last_inbound_at)
            )
        ).all()
    )
    waiting = await waiting_since_many(db, project, leads, now_ms)
    # Team-only teammates aren't handed chats outside their teams.
    team_only = await team_only_scopes(db, project.id)

    def pool_for(meta: dict[str, Any]) -> list[str]:
        members = team_members.get(meta.get("team_id"))  # type: ignore[arg-type]
        if members is None:
            return [u for u in candidates if u not in team_only]
        return [u for u in candidates if u in members]

    def needs_someone(lead: Lead) -> bool:
        """Nobody has it, and somebody here can take it."""
        meta = lead.metadata_json or {}
        owner = meta.get("assigned_to")
        return auto_assign and (not owner or owner in away) and bool(pool_for(meta))

    def to_do(lead: Lead) -> bool:
        """Is there anything to do for this chat now? One nobody can take waits for the next run."""
        since = waiting.get(lead.subscriber_id)
        if since is None:
            return False
        if needs_someone(lead):
            return True
        meta = lead.metadata_json or {}
        return (
            overdue_alert
            and meta.get("overdue_alerted") != since
            and working_ms_between(project, since, now_ms) // 60000 >= target
        )

    pushes: list[tuple[str, list[str], str, str]] = []
    # Customers without anyone come before alerts about the rest; each longest waiting first.
    todo = sorted(
        (ld for ld in leads if to_do(ld)),
        key=lambda ld: (not needs_someone(ld), waiting[ld.subscriber_id]),
    )
    stop_at = time.monotonic() + MAX_SECONDS_PER_RUN
    for lead in todo[:MAX_CHATS_PER_RUN]:
        if time.monotonic() > stop_at:
            break
        await lock_lead(db, lead)
        since = await waiting_since(db, project, lead, now_ms)
        if since is None:  # answered or closed a moment ago
            await db.commit()
            continue
        meta: dict[str, Any] = dict(lead.metadata_json or {})
        name = contact_name(lead)
        members = team_members.get(meta.get("team_id"))  # type: ignore[arg-type]
        assigned: str | None = None

        # A customer waiting on someone who went Away is handed to someone available.
        away_owner = meta.get("assigned_to") if meta.get("assigned_to") in away else None
        if auto_assign and (not meta.get("assigned_to") or away_owner):
            pick = await next_assignee(project, pool_for(meta))
            if pick:
                if away_owner:
                    meta["reassigned_from"] = away_owner
                meta["assigned_to"] = pick
                lead.metadata_json = meta
                await add_notifications(
                    db, project.id, [pick], "chat", lead.subscriber_id,
                    "New chat assigned to you", name,
                )
                pushes.append((lead.subscriber_id, [pick], "New chat assigned to you", name))
                assigned = pick
                done["assigned"] += 1

        waited_min = working_ms_between(project, since, now_ms) // 60000
        if overdue_alert and waited_min >= target and meta.get("overdue_alerted") != since:
            assignee = meta.get("assigned_to")
            who = [assignee] if assignee in team else (members or team)
            who = [u for u in who if u not in team_only or team_only[u].allows(lead)]
            title = f"Overdue: {name} waiting {waited_min} min"
            body = (
                "Assigned to you" if assignee in team
                else "No one in the team has picked up this chat" if members
                else "No one is assigned to this chat"
            )
            await add_notifications(db, project.id, who, "overdue", lead.subscriber_id, title, body)
            pushes.append((lead.subscriber_id, who, title, body))
            meta["overdue_alerted"] = since
            lead.metadata_json = meta
            done["alerted"] += 1

        # One chat at a time: the customer can keep writing while the others are looked at.
        await db.commit()
        if assigned:
            await publish_inbox_event(
                project.id, lead.subscriber_id, "lead.updated", {"assigned_to": assigned}
            )

    for sid, who, title, body in pushes:
        await _push(project, sid, who, title, body)
    return done


async def run_chat_routing(db: AsyncSession, now_ms: int) -> dict[str, int]:
    """Cron entry point: every project that turned either option on."""
    total = {"assigned": 0, "alerted": 0}
    for pid in (await db.scalars(select(Project.id))).all():
        # One at a time: after a failure, the rollback forgets every project already loaded.
        project = await db.get(Project, pid)
        if project is None:
            continue
        s = ticket_settings(project)
        if not (s.get("auto_assign") or s.get("overdue_alert")):
            continue
        try:
            got = await route_project(db, project, now_ms)
        except Exception:
            logger.exception("Chat routing failed for project %s", pid)
            await db.rollback()
            continue
        total["assigned"] += got["assigned"]
        total["alerted"] += got["alerted"]
    return total
