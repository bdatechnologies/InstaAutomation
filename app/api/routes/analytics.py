"""Dashboard analytics and contacts directory routes, scoped to the selected project."""

import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from statistics import median
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, delete, desc, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_admin, get_project
from app.api.routes.inbox_teams import given_to_team, project_teams
from app.core.config import get_settings
from app.core.database import get_db, room_to_count
from app.models.flow import Flow, FlowSend
from app.models.lead import Lead, LeadTag
from app.models.link import LinkClick, TrackedLink
from app.models.message import Message
from app.models.project import Project
from app.models.setting import AppSetting
from app.models.team import ProjectMember, TeamUser
from app.models.ticket import Ticket, TicketEvent
from app.services import custom_fields as cf
from app.services.audit import audited
from app.services.chat_rounds import load_rounds, only_these, period_start_ms
from app.services.contact_list import NAMED, Channel, Moment, last_active, matching
from app.services.conversations import delete_conversation
from app.services.media.cleanup import schedule_media_cleanup
from app.services.media.cloudinary_svc import storage_usage
from app.services.shared_result import in_turns, shared_result
from app.services.tickets import ACTIVE

router = APIRouter(prefix="/api", tags=["analytics"])

# Also in ContactsPage.tsx.
MAX_LISTED = 5000  # contacts sent to the Contacts page, newest first


@router.get("/analytics/summary")
async def analytics_summary(
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """The four numbers at the top of the Dashboard."""
    pid = project.id
    return await shared_result(f"instaflow:{pid}:summary", lambda: _count_summary(db, pid))


async def _count_summary(db: AsyncSession, pid: int) -> dict[str, Any]:
    async def count(stmt: Any) -> int:
        return int(await db.scalar(stmt) or 0)

    total_leads = await count(
        select(func.count())
        .select_from(Lead)
        .where(Lead.project_id == pid, Lead.is_test.is_(False))
    )
    # Every message but the test chats': quicker than looking up the chat of each one.
    all_messages = await count(
        select(func.count()).select_from(Message).where(Message.project_id == pid)
    )
    test_messages = await count(
        select(func.count())
        .select_from(Lead)
        .join(
            Message,
            (Lead.project_id == Message.project_id) & (Lead.subscriber_id == Message.subscriber_id),
        )
        .where(Lead.project_id == pid, Lead.is_test.is_(True))
    )
    total_sends = await count(
        select(func.count())
        .select_from(FlowSend)
        .join(Flow, Flow.id == FlowSend.flow_id)
        .where(Flow.project_id == pid, FlowSend.status == "sent")
    )
    # Of the links given out (one per person and address), how many were opened. Someone who
    # opens theirs five times counts once: counting clicks went past 100%.
    links = await count(
        select(func.count()).select_from(TrackedLink).where(TrackedLink.project_id == pid)
    )
    opened = await count(
        select(func.count())
        .select_from(TrackedLink)
        .where(TrackedLink.project_id == pid, TrackedLink.code.in_(select(LinkClick.code)))
    )
    return {
        "leads": total_leads,
        "messages": all_messages - test_messages,
        "flow_sends": total_sends,
        "ctr_percent": round(opened / links * 100, 1) if links else 0.0,
    }


# Two whole weeks to compare, and today.
TREND_DAYS = 15


@router.get("/analytics/trend")
async def analytics_trend(
    tz_offset_min: int = Query(default=0, ge=-720, le=840),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """The small lines on the Dashboard's cards: new ones each day, oldest first, today last.

    Asked for apart from the totals, which never wait for it.
    """
    pid = project.id
    return await shared_result(
        f"instaflow:{pid}:trend:{tz_offset_min}", lambda: _count_trend(db, pid, tz_offset_min)
    )


async def _count_trend(db: AsyncSession, pid: int, tz_offset_min: int) -> dict[str, Any]:
    await room_to_count(db)
    day_ms = 86_400_000
    offset_ms = tz_offset_min * 60_000
    since_ms = period_start_ms(int(time.time() * 1000), TREND_DAYS, tz_offset_min)
    first_day = (since_ms + offset_ms) // day_ms

    async def by_day(at_ms: Any, query: Any) -> list[int]:
        nr = ((at_ms + offset_ms) // day_ms).label("nr")
        days = [0] * TREND_DAYS
        rows = await db.execute(
            query.add_columns(nr, func.count()).where(at_ms >= since_ms).group_by(nr)
        )
        for day, count in rows.all():
            if 0 <= (i := int(day) - first_day) < TREND_DAYS:
                days[i] = count
        return days

    all_messages = await by_day(
        Message.created_at_ms, select().select_from(Message).where(Message.project_id == pid)
    )
    # As in the totals: only the few test chats are looked up, not the chat of every message.
    test_messages = await by_day(
        Message.created_at_ms,
        select()
        .select_from(Lead)
        .join(
            Message,
            (Lead.project_id == Message.project_id) & (Lead.subscriber_id == Message.subscriber_id),
        )
        .where(Lead.project_id == pid, Lead.is_test.is_(True)),
    )
    sends = await by_day(
        FlowSend.created_at_ms,
        select()
        .select_from(FlowSend)
        .join(Flow, Flow.id == FlowSend.flow_id)
        .where(Flow.project_id == pid, FlowSend.status == "sent"),
    )
    starts = [
        datetime.fromtimestamp((since_ms + i * day_ms) / 1000, UTC) for i in range(TREND_DAYS + 1)
    ]
    new_leads = (
        await db.execute(
            select(
                *(
                    func.count().filter(Lead.created_at >= start, Lead.created_at < end)
                    for start, end in zip(starts, starts[1:], strict=False)
                )
            ).where(
                Lead.project_id == pid, Lead.is_test.is_(False), Lead.created_at >= starts[0]
            )
        )
    ).one()
    return {
        "days": [
            (date(1970, 1, 1) + timedelta(days=first_day + i)).isoformat()
            for i in range(TREND_DAYS)
        ],
        "leads": list(new_leads),
        "messages": [n - t for n, t in zip(all_messages, test_messages, strict=True)],
        "flow_sends": sends,
    }


@router.get("/contacts")
async def list_contacts(
    q: str = "",
    channel: Channel = "all",
    tag: str = "",
    from_ms: Moment = None,
    to_ms: Moment = None,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    """The contacts a search and filters find, latest message first: at most MAX_LISTED, the
    ones active last. The page only sends filters when there are more than that."""
    # Only what a row shows: whole contacts took seconds when several people looked at once.
    top = (
        select(
            Lead.subscriber_id,
            Lead.username,
            Lead.first_name,
            Lead.email,
            Lead.metadata_json["phone"].as_string().label("phone"),
            Lead.channel,
            Lead.profile_pic_url,
            Lead.status,
            Lead.stage,
            Lead.created_at,
        )
        .where(*matching(project.id, q, channel, tag, from_ms, to_ms))
        .order_by(desc(last_active))
        .limit(MAX_LISTED)
        .subquery()
    )
    # Each person's newest message, looked up one by one: reading all messages to find them
    # took half a second with a million of them.
    newest = (
        select(Message.created_at_ms)
        .where(Message.project_id == project.id, Message.subscriber_id == top.c.subscriber_id)
        .order_by(desc(Message.id))
        .limit(1)
        .correlate(top)
        .scalar_subquery()
    )
    in_order = (
        select(LeadTag.tag)
        .where(LeadTag.project_id == project.id, LeadTag.subscriber_id == top.c.subscriber_id)
        .order_by(LeadTag.created_at)
        .correlate(top)
        .subquery()
    )
    split = "\x1f"  # tags may have commas
    tags = select(func.aggregate_strings(in_order.c.tag, split)).correlate(top).scalar_subquery()
    listed = select(top, newest.label("last_at"), tags.label("tags"))
    people = (await db.execute(listed)).all()
    tickets: dict[str, int] = {}
    if people:
        counted = await db.execute(
            select(Ticket.subscriber_id, func.count())
            .where(Ticket.project_id == project.id, Ticket.status.in_(ACTIVE))
            .group_by(Ticket.subscriber_id)
        )
        tickets = {sid: n for sid, n in counted.all()}

    people = sorted(
        people, key=lambda p: p.last_at or int(p.created_at.timestamp() * 1000), reverse=True
    )
    return JSONResponse(
        [
            {
                "subscriber_id": p.subscriber_id,
                "username": p.username,
                "first_name": p.first_name,
                "email": p.email,
                "phone": p.phone or None,
                "channel": p.channel,
                "profile_pic_url": p.profile_pic_url,
                "status": p.status,
                "stage": p.stage,
                "created_at": p.created_at.isoformat(),
                "last_message_at": p.last_at,
                "tags": p.tags.split(split) if p.tags else [],
                "active_tickets": tickets.get(p.subscriber_id, 0),
            }
            for p in people
        ]
    )


@router.get("/contacts/overview")
async def contacts_overview(
    q: str = "",
    tag: str = "",
    from_ms: Moment = None,
    to_ms: Moment = None,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """The true numbers for a project with more contacts than the page lists: how many the
    search finds on each channel, and every tag, whoever is on the page."""
    by_channel = await db.execute(
        select(Lead.channel, func.count())
        .where(*matching(project.id, q, "all", tag, from_ms, to_ms))
        .group_by(Lead.channel)
    )
    channels: dict[str, int] = {}
    for name, n in by_channel.all():
        name = name if name in NAMED else "web"
        channels[name] = channels.get(name, 0) + n
    by_tag = await db.execute(
        select(LeadTag.tag, func.count())
        .where(LeadTag.project_id == project.id)
        .group_by(LeadTag.tag)
    )
    used = await db.scalars(
        select(Lead.channel).where(Lead.project_id == project.id).distinct()
    )
    first = await db.scalar(select(func.min(Lead.created_at)).where(Lead.project_id == project.id))
    return {
        "channels": channels,
        "used": sorted({c if c in NAMED else "web" for c in used.all()}),
        "tags": [
            {"tag": name, "count": n}
            for name, n in sorted(by_tag.all(), key=lambda t: (-t[1], t[0].lower(), t[0]))
        ],
        "first_at": first.isoformat() if first else None,
    }


class DeleteContactsRequest(BaseModel):
    subscriber_ids: list[str] = Field(min_length=1, max_length=50)


@router.post(
    "/contacts/delete",
    dependencies=[Depends(audited("Deleted contacts"))],
)
async def delete_contacts(
    body: DeleteContactsRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, int]:
    """Permanently delete contacts with their chats, tickets and files. Admins only (as is the
    whole Contacts page): it can't be undone. The page sends large selections in batches."""
    project_id = project.id
    found = (
        await db.scalars(
            select(Lead.subscriber_id).where(
                Lead.project_id == project_id, Lead.subscriber_id.in_(body.subscriber_ids)
            )
        )
    ).all()
    for subscriber_id in found:
        media = await delete_conversation(db, project_id, subscriber_id, with_merged=True)
        await schedule_media_cleanup(getattr(request.app.state, "arq", None), media)
    return {"deleted": len(found)}


class TagContactsRequest(BaseModel):
    subscriber_ids: list[str] = Field(min_length=1, max_length=500)
    tag: str = Field(min_length=1, max_length=128)
    remove: bool = False


@router.post("/contacts/tags")
async def tag_contacts(
    body: TagContactsRequest,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, list[str]]:
    """Give several contacts a tag, or take it away. Returns who really changed, so that Undo
    leaves everyone else as they were."""
    tag = body.tag.strip()
    if not tag:
        raise HTTPException(status_code=400, detail="Type a tag first.")
    found = select(Lead.subscriber_id).where(
        Lead.project_id == project.id, Lead.subscriber_id.in_(body.subscriber_ids)
    )
    tagged = (
        LeadTag.project_id == project.id,
        LeadTag.tag == tag,
        LeadTag.subscriber_id.in_(body.subscriber_ids),
    )
    have = set((await db.scalars(select(LeadTag.subscriber_id).where(*tagged))).all())
    if body.remove:
        changed = sorted(have)
        await db.execute(delete(LeadTag).where(*tagged))
    else:
        changed = [sid for sid in (await db.scalars(found)).all() if sid not in have]
        if changed:
            rows = [{"project_id": project.id, "subscriber_id": sid, "tag": tag} for sid in changed]
            await db.execute(pg_insert(LeadTag).values(rows).on_conflict_do_nothing())
    await db.commit()
    return {"changed": changed}


@router.get("/storage", dependencies=[Depends(get_current_admin)])
async def file_storage() -> dict[str, Any]:
    """How full the file storage is. One account for all projects, so for admins only."""
    return {"usage": await storage_usage()}


@router.get("/reports")
async def get_reports(
    days: int = Query(default=7, ge=1, le=90),
    tz_offset_min: int = Query(default=0, ge=-720, le=840),
    team: str | None = Query(default=None, pattern=r"^(none|\d{1,9})$"),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Comprehensive Intercom-style Reports metrics for the selected project and date range.

    `team` narrows everything to one team's chats ("none": chats with no team). A chat
    counts for the team it is given to now.
    """
    return await shared_result(
        f"instaflow:{project.id}:report:{days}:{tz_offset_min}:{team or 'all'}",
        lambda: _count_report(db, project, days, tz_offset_min, team),
    )


async def _count_report(
    db: AsyncSession, project: Project, days: int, tz_offset_min: int, team: str | None
) -> dict[str, Any]:
    await room_to_count(db)
    pid = project.id
    now_ms = int(time.time() * 1000)
    since_ms = period_start_ms(now_ms, days, tz_offset_min)
    offset_td = timedelta(minutes=tz_offset_min)

    teams = await project_teams(db, pid)
    team_names = {t.id: t.name for t in teams}

    def team_of(ld: Any) -> int | None:
        tid = ld.team_id
        return tid if tid in team_names else None

    in_report: list[Any] = [Lead.project_id == pid, Lead.is_test.is_(False)]
    if team is not None:
        in_report.append(given_to_team(team, team_names))
    chats_in_report = tuple(in_report)

    lately = select(Message.subscriber_id).where(
        Message.project_id == pid, Message.created_at_ms >= since_ms
    )
    # When the customer rated: the ticket's own times move on when it is reopened or changed.
    rated_at = func.coalesce(
        select(func.max(TicketEvent.created_at_ms))
        .where(TicketEvent.ticket_id == Ticket.id, TicketEvent.kind == "rated")
        .correlate(Ticket)
        .scalar_subquery(),
        Ticket.resolved_at_ms,
        Ticket.created_at_ms,
    )
    rated = (
        Ticket.project_id == pid,
        Ticket.rating.between(1, 5),
        Ticket.updated_at_ms >= since_ms,  # rating it counts as an update: skips the old ones
        rated_at >= since_ms,
    )
    # Only the chats this period is about, and only the columns the report reads: with years of
    # chats, reading them all takes seconds.
    leads: list[Any] = list(
        (
            await db.execute(
                select(
                    Lead.subscriber_id,
                    Lead.username,
                    Lead.first_name,
                    Lead.channel,
                    Lead.status,
                    Lead.conversation_status,
                    Lead.closed_at,
                    Lead.last_closed_at_ms,
                    Lead.handed_at_ms,
                    *(
                        Lead.metadata_json[key].label(key)
                        for key in ("team_id", "assigned_to", "conversation_rating")
                    ),
                ).where(
                    *in_report,
                    or_(
                        Lead.closed_at >= since_ms,
                        Lead.metadata_json["conversation_rating"]["rated_at_ms"].as_float()
                        >= since_ms,
                        Lead.subscriber_id.in_(lately),
                        Lead.subscriber_id.in_(select(Ticket.subscriber_id).where(*rated)),
                    ),
                )
            )
        ).all()
    )
    # As the Inbox counts them.
    team_now = Lead.metadata_json["team_id"].as_integer()
    open_by_team: Counter[int | None] = Counter()
    for tid, count in (
        await db.execute(
            select(team_now, func.count())
            .where(*in_report, Lead.conversation_status == "open", Lead.status != "blocked")
            .group_by(team_now)
        )
    ).all():
        open_by_team[tid if tid in team_names else None] += count
    lead_by_sub = {ld.subscriber_id: ld for ld in leads}

    in_report += only_these(lead_by_sub)

    # The database counts the messages; reading them all here would hold up the whole app.
    def counted(*columns: Any) -> Any:
        return (
            select(*columns)
            .select_from(Message)
            .join(
                Lead,
                and_(
                    Lead.project_id == Message.project_id,
                    Lead.subscriber_id == Message.subscriber_id,
                ),
            )
            .where(Message.project_id == pid, Message.created_at_ms >= since_ms, *in_report)
        )

    local_ms = Message.created_at_ms + tz_offset_min * 60_000
    hour_nr = (local_ms // 3_600_000).label("hour_nr")
    day_nr = (local_ms // 86_400_000).label("day_nr")
    by_hour = (
        await db.execute(
            counted(hour_nr, Message.role, func.count()).group_by(hour_nr, Message.role)
        )
    ).all()
    # Each chat once a day, then counted: much faster than count(distinct).
    seen = counted(day_nr, Message.subscriber_id).distinct().subquery()
    chats_by_day = (
        await db.execute(select(seen.c.day_nr, func.count()).group_by(seen.c.day_nr))
    ).all()

    # Pre-build daily buckets in the caller's local timezone.
    end_day = (datetime.fromtimestamp(now_ms / 1000, UTC) + offset_td).date()
    start_day = (datetime.fromtimestamp(since_ms / 1000, UTC) + offset_td).date()
    daily_map: dict[str, dict[str, Any]] = {}
    cur_day = start_day
    while cur_day <= end_day:
        key = cur_day.isoformat()
        daily_map[key] = {
            "date": key,
            "label": cur_day.strftime("%b %d").replace(" 0", " "),
            "inbound": 0,
            "bot": 0,
            "human": 0,
            "conversations": 0,
            # Of the chats closed that day: how many got a reply, and how many only the bot answered.
            "closed_answered": 0,
            "bot_solved": 0,
            # The team's first replies that day, and the usual wait for one.
            "team_replied": 0,
            "team_reply_ms": None,
        }
        cur_day += timedelta(days=1)

    hourly_counts = [0] * 24
    inbound_count = 0
    bot_count = 0
    human_count = 0

    def day_key(nr: int) -> str:
        return (date(1970, 1, 1) + timedelta(days=int(nr))).isoformat()

    for nr, role, count in by_hour:
        day = daily_map.get(day_key(nr // 24))
        if role == "lead":
            inbound_count += count
            hourly_counts[nr % 24] += count
        elif role == "bot":
            bot_count += count
        elif role == "agent":
            human_count += count
        kind = {"lead": "inbound", "bot": "bot", "agent": "human"}.get(role)
        if day is not None and kind:
            day[kind] += count
    for nr, count in chats_by_day:
        if (day := daily_map.get(day_key(nr))) is not None:
            day["conversations"] = count

    # Per chat: who wrote in the period, how often, and when first and last.
    per_sub: dict[str, list[Any]] = {}
    for row in (
        await db.execute(
            counted(
                Message.subscriber_id,
                Message.role,
                Message.author,
                func.count().label("messages"),
                func.min(Message.created_at_ms).label("first_ms"),
                func.max(Message.created_at_ms).label("last_ms"),
            ).group_by(Message.subscriber_id, Message.role, Message.author)
        )
    ).all():
        if row.subscriber_id in lead_by_sub:
            per_sub.setdefault(row.subscriber_id, []).append(row)

    first_reply_diffs: list[int] = []
    human_reply_diffs: list[int] = []
    close_diffs: list[int] = []
    bot_solved = 0
    closed_answered = 0  # closed chats that got any reply: what bot_solved is a share of

    # Per-teammate aggregation
    agent_replies: dict[str, int] = {}
    agent_subs: dict[str, set[str]] = {}
    agent_diffs: dict[str, list[int]] = {}
    agent_closed: dict[str, int] = {}

    waits_by_day: dict[str, list[int]] = {}

    def day_of(at_ms: int) -> str:
        return day_key((at_ms + tz_offset_min * 60_000) // 86_400_000)

    sub_human_diff: dict[str, int] = {}
    sub_close_diff: dict[str, int] = {}

    admin_uname = get_settings().ADMIN_USERNAME
    async for sub_id, wrote in in_turns(per_sub.items()):
        first_lead = min((w.first_ms for w in wrote if w.role == "lead"), default=None)
        first_any_reply = min(
            (w.first_ms for w in wrote if w.role in ("bot", "agent")), default=None
        )
        if first_lead is not None and first_any_reply is not None and first_any_reply >= first_lead:
            first_reply_diffs.append(first_any_reply - first_lead)

        for w in wrote:
            if w.role == "agent":
                author_key = w.author or admin_uname
                agent_replies[author_key] = agent_replies.get(author_key, 0) + w.messages
                agent_subs.setdefault(author_key, set()).add(sub_id)

    rounds = await load_rounds(db, pid, lead_by_sub, since_ms)
    async for sub_id, rnd in in_turns(rounds.items()):
        ld = lead_by_sub[sub_id]
        first_team = rnd.first_team_reply
        wait = rnd.team_wait_ms
        if first_team is not None and wait is not None and first_team[0] >= since_ms:
            human_reply_diffs.append(wait)
            sub_human_diff[sub_id] = wait
            waits_by_day.setdefault(day_of(first_team[0]), []).append(wait)
            agent_diffs.setdefault(first_team[1] or admin_uname, []).append(wait)
        if ld.conversation_status == "closed" and ld.closed_at and ld.closed_at >= since_ms:
            asked_at = rnd.asked_at
            if asked_at is not None and ld.closed_at >= asked_at:
                close_diffs.append(ld.closed_at - asked_at)
                sub_close_diff[sub_id] = ld.closed_at - asked_at
            if rnd.has_bot or first_team is not None:
                closed_answered += 1
                bot_solved += rnd.solved_by_bot
                if (day := daily_map.get(day_of(ld.closed_at))) is not None:
                    day["closed_answered"] += 1
                    day["bot_solved"] += rnd.solved_by_bot
    for key, waits in waits_by_day.items():
        if (day := daily_map.get(key)) is not None:
            day["team_replied"] = len(waits)
            day["team_reply_ms"] = int(median(waits))

    closed_in_range = 0
    async for ld in in_turns(leads):
        if ld.conversation_status == "closed" and ld.closed_at and ld.closed_at >= since_ms:
            closed_in_range += 1
            owner = ld.assigned_to
            if not owner:
                signed = [
                    w for w in per_sub.get(ld.subscriber_id, []) if w.role == "agent" and w.author
                ]
                owner = max(signed, key=lambda w: w.last_ms).author if signed else None
            if owner:
                agent_closed[owner] = agent_closed.get(owner, 0) + 1

    # Resolve team member metadata (TeamUser + admin)
    team_rows = list(
        (
            await db.scalars(
                select(TeamUser)
                .join(ProjectMember, ProjectMember.user_id == TeamUser.id)
                .where(ProjectMember.project_id == pid)
                .order_by(TeamUser.id)
            )
        ).all()
    )
    team_by_uname = {t.username: t for t in team_rows}
    admin_uname = get_settings().ADMIN_USERNAME
    admin_setting = await db.scalar(
        select(AppSetting).where(AppSetting.key == f"user_avatar:{admin_uname}")
    )
    admin_avatar = admin_setting.value if admin_setting and admin_setting.value else None

    seen_unames = list(
        dict.fromkeys(
            [t.username for t in team_rows]
            + list(agent_replies.keys())
            + list(agent_closed.keys())
        )
    )
    team_out: list[dict[str, Any]] = []
    for uname in seen_unames:
        if uname == admin_uname:
            display = "Team (Admin)" if uname.lower() == "admin" else uname
            avatar = admin_avatar
        elif uname in team_by_uname:
            display = team_by_uname[uname].display_name
            avatar = team_by_uname[uname].avatar_url
        else:
            display = uname
            avatar = None
        diffs = agent_diffs.get(uname, [])
        team_out.append(
            {
                "username": uname,
                "name": display,
                "avatar_url": avatar,
                "replies": agent_replies.get(uname, 0),
                "conversations": len(agent_subs.get(uname, set())),
                "closed": agent_closed.get(uname, 0),
                "median_reply_ms": int(median(diffs)) if diffs else None,
            }
        )
    team_out.sort(key=lambda r: (-r["replies"], -r["closed"], r["name"]))

    # Combined CSAT: ticket ratings + closed-chat ratings
    dist = {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0}
    rating_values: list[int] = []
    recent_ratings: list[dict[str, Any]] = []

    tickets = (
        await db.execute(
            select(
                Ticket.id,
                Ticket.subscriber_id,
                Ticket.rating,
                Ticket.rating_comment,
                rated_at.label("at_ms"),
            ).where(*rated)
        )
    ).all()
    sub_ratings: dict[str, list[int]] = {}
    for tk in tickets:
        if tk.subscriber_id in lead_by_sub:
            sub_ratings.setdefault(tk.subscriber_id, []).append(int(tk.rating))
            dist[str(tk.rating)] += 1
            rating_values.append(int(tk.rating))
            recent_ratings.append(
                {
                    "source": "ticket",
                    "label": f"#TKT-{tk.id}",
                    "rating": int(tk.rating),
                    "comment": tk.rating_comment,
                    "at_ms": tk.at_ms,
                }
            )

    for ld in leads:
        cr = ld.conversation_rating
        if isinstance(cr, dict):
            val = cr.get("rating")
            at_ms = int(cr.get("rated_at_ms") or 0)
            if isinstance(val, int) and 1 <= val <= 5 and at_ms >= since_ms:
                sub_ratings.setdefault(ld.subscriber_id, []).append(val)
                dist[str(val)] += 1
                rating_values.append(val)
                recent_ratings.append(
                    {
                        "source": "chat",
                        "label": ld.first_name or (f"@{ld.username}" if ld.username else ld.subscriber_id),
                        "rating": val,
                        "comment": cr.get("comment"),
                        "at_ms": at_ms,
                    }
                )

    recent_ratings.sort(key=lambda x: -x["at_ms"])

    # By team: each chat counts for the team it is given to now ("No team" last).
    by_team: dict[int | None, dict[str, Any]] = {}

    def bucket(tid: int | None) -> dict[str, Any]:
        if tid not in by_team:
            by_team[tid] = {
                "subs": set(), "open": 0, "closed": 0, "replies": 0,
                "reply": [], "close": [], "ratings": [],
            }
        return by_team[tid]

    for t in teams:
        bucket(t.id)
    for tid, count in open_by_team.items():
        bucket(tid)["open"] = count
    async for ld in in_turns(leads):
        b = bucket(team_of(ld))
        sid = ld.subscriber_id
        if ld.conversation_status == "closed" and ld.closed_at and ld.closed_at >= since_ms:
            b["closed"] += 1
        if sid in per_sub:
            b["subs"].add(sid)
            b["replies"] += sum(w.messages for w in per_sub[sid] if w.role == "agent")
        if sid in sub_human_diff:
            b["reply"].append(sub_human_diff[sid])
        if sid in sub_close_diff:
            b["close"].append(sub_close_diff[sid])
        b["ratings"].extend(sub_ratings.get(sid, []))
    teams_out = [
        {
            "team_id": tid,
            "name": team_names.get(tid, "No team") if tid is not None else "No team",
            "conversations": len(b["subs"]),
            "open": b["open"],
            "closed": b["closed"],
            "human_replies": b["replies"],
            "median_human_reply_ms": int(median(b["reply"])) if b["reply"] else None,
            "median_close_ms": int(median(b["close"])) if b["close"] else None,
            "csat_average": round(sum(b["ratings"]) / len(b["ratings"]), 2)
            if b["ratings"]
            else None,
            "csat_count": len(b["ratings"]),
        }
        for tid, b in by_team.items()
    ]
    teams_out.sort(key=lambda r: (r["team_id"] is None, -r["conversations"], r["name"].lower()))

    return {
        "fields": await _field_breakdown(db, project, set(per_sub), chats_in_report, since_ms),
        "days": days,
        "summary": {
            "conversations": len(per_sub),
            "inbound_messages": inbound_count,
            "bot_replies": bot_count,
            "human_replies": human_count,
            "open_conversations": sum(open_by_team.values()),
            "closed_conversations": closed_in_range,
            "median_first_reply_ms": int(median(first_reply_diffs)) if first_reply_diffs else None,
            "median_human_reply_ms": int(median(human_reply_diffs)) if human_reply_diffs else None,
            "median_close_ms": int(median(close_diffs)) if close_diffs else None,
            "bot_solved": bot_solved,
            "closed_answered": closed_answered,
            "bot_solved_pct": round((bot_solved / closed_answered) * 100, 1)
            if closed_answered > 0
            else None,
        },
        "channels": Counter(lead_by_sub[sid].channel for sid in per_sub),
        "daily_volume": list(daily_map.values()),
        "hourly_volume": [
            {"hour": h, "label": f"{h:02d}", "count": hourly_counts[h]} for h in range(24)
        ],
        "team": team_out,
        "teams": teams_out,
        "team_filter": team,
        "csat": {
            "average": round(sum(rating_values) / len(rating_values), 2) if rating_values else None,
            "count": len(rating_values),
            "distribution": dist,
            "recent": recent_ratings[:10],
        },
    }


async def _field_breakdown(
    db: AsyncSession,
    project: Project,
    active_subs: set[str],
    chats_in_report: tuple[Any, ...],
    since_ms: int,
) -> list[dict[str, Any]]:
    """How often each answer was picked for dropdown and yes/no fields, in the period.

    Chat fields count the chats with messages in the period; ticket fields count the tickets
    opened in it."""
    fields = [
        f for f in cf.definitions(project.custom_fields) if f.get("type") in ("select", "yesno")
    ]
    if not fields:
        return []
    chat_values: list[dict[str, Any]] = []
    if any(f["applies_to"] == "chat" for f in fields):
        filled = select(Lead.subscriber_id, Lead.metadata_json["fields"]).where(
            Lead.project_id == project.id,
            Lead.is_test.is_(False),
            Lead.subscriber_id.in_(
                select(Message.subscriber_id).where(
                    Message.project_id == project.id, Message.created_at_ms >= since_ms
                )
            ),
        )
        chat_values = [
            answers or {} for sid, answers in (await db.execute(filled)).all() if sid in active_subs
        ]
    ticket_values: list[dict[str, Any]] = []
    if any(f["applies_to"] == "ticket" for f in fields):
        ticket_values = [
            dict(v or {})
            for v in (
                await db.scalars(
                    select(Ticket.fields)
                    .join(
                        Lead,
                        and_(
                            Lead.project_id == Ticket.project_id,
                            Lead.subscriber_id == Ticket.subscriber_id,
                        ),
                    )
                    .where(
                        Ticket.project_id == project.id,
                        Ticket.created_at_ms >= since_ms,
                        *chats_in_report,
                    )
                )
            ).all()
        ]
    out: list[dict[str, Any]] = []
    for f in fields:
        rows = chat_values if f["applies_to"] == "chat" else ticket_values
        counts: dict[str, int] = {}
        for values in rows:
            if f["id"] in values:
                label = cf.display(f, values[f["id"]])
                counts[label] = counts.get(label, 0) + 1
        order = f["options"] if f["type"] == "select" else ["Yes", "No"]
        out.append(
            {
                "id": f["id"],
                "label": f["label"],
                "applies_to": f["applies_to"],
                "total": len(rows),
                "filled": sum(counts.values()),
                "values": [
                    {"value": v, "count": counts.get(v, 0)} for v in order
                ],
            }
        )
    return out
