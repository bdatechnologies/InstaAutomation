"""Downloads: contacts and chats as CSV (open in Excel), and one chat's transcript as text."""

import asyncio
import csv
import io
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy import case, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_inbox_project, get_project
from app.api.routes.inbox_teams import given_to_team, project_teams
from app.core.database import get_db, room_to_count
from app.models.lead import Lead, LeadTag
from app.models.message import Message
from app.models.project import Project
from app.services import custom_fields as cf
from app.services.audit import audited
from app.services.chat_access import lead_visible
from app.services.chat_rounds import period_start_ms
from app.services.contact_list import Channel, Moment, matching
from app.services.conversations import whole_chat

router = APIRouter(prefix="/api/exports", tags=["exports"])

TAG_SPLIT = "\x1f"  # tags may have commas
WHO = {"lead": "Customer", "bot": "Bot", "agent": "Team"}
CHANNEL = {"web": "Chatbot", "instagram": "Instagram", "email": "Email", "whatsapp": "WhatsApp", "telegram": "Telegram"}


def _cell(value: Any) -> str:
    """Excel-safe text: a leading = + - @ would otherwise run as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _csv_file(text: str, filename: str) -> Response:
    # The BOM makes Excel read names in Hindi, Bengali, emoji etc. correctly.
    return Response(
        content="﻿" + text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _csv(header: list[str], rows: list[list[Any]], filename: str) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([[_cell(v) for v in row] for row in rows])
    return _csv_file(out.getvalue(), filename)


def _ts_ms(dt: datetime) -> int:
    aware = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    return int(aware.timestamp() * 1000)


def _local(ms: int | None, tz_offset_min: int) -> str:
    if not ms:
        return ""
    at = datetime.fromtimestamp(ms / 1000, UTC) + timedelta(minutes=tz_offset_min)
    return at.strftime("%Y-%m-%d %H:%M")


def _name(lead: Any) -> str:
    return lead.first_name or (f"@{lead.username}" if lead.username else "") or "Visitor"


def _slug(project: Project) -> str:
    return _ascii_slug(project.name.lower()) or "project"


def _ascii_slug(text: str) -> str:
    """Letters and digits only: download file names must be plain ASCII."""
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in text).strip("-")


def _tags_of_lead() -> Any:
    return (
        select(func.aggregate_strings(LeadTag.tag, TAG_SPLIT))
        .where(
            LeadTag.project_id == Lead.project_id, LeadTag.subscriber_id == Lead.subscriber_id
        )
        .correlate(Lead)
        .scalar_subquery()
    )


def _rating(given: Any) -> tuple[Any, Any]:
    if isinstance(given, dict) and isinstance(given.get("rating"), int):
        return given["rating"], given.get("comment") or ""
    return "", ""


@router.get(
    "/contacts.csv",
    dependencies=[Depends(audited("Downloaded contacts"))],
)
async def export_contacts(
    q: str = "",
    channel: Channel = "all",
    tag: str = "",
    from_ms: Moment = None,
    to_ms: Moment = None,
    tz_offset_min: int = Query(default=330, ge=-720, le=840),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    """Every contact matching the Contacts page's search, channel, tag and period."""
    found = await db.stream(
        select(
            Lead.first_name,
            Lead.username,
            Lead.email,
            Lead.metadata_json["phone"].as_string().label("phone"),
            Lead.channel,
            Lead.status,
            Lead.conversation_status,
            Lead.created_at,
            Lead.last_inbound_at,
            _tags_of_lead().label("tags"),
        )
        .where(*matching(project.id, q, channel, tag, from_ms, to_ms))
        .order_by(desc(Lead.created_at))
        .execution_options(yield_per=1000)
    )
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "Name", "Username", "Email", "Phone", "Channel", "Tags", "Chat status",
        "First seen", "Last message",
    ])

    def write(people: Any) -> None:
        writer.writerows(
            [
                _cell(value)
                for value in (
                    p.first_name,
                    p.username,
                    p.email,
                    p.phone,
                    CHANNEL.get(p.channel, p.channel),
                    ", ".join(sorted((p.tags or "").split(TAG_SPLIT))),
                    "Blocked" if p.status == "blocked" else p.conversation_status.title(),
                    _local(_ts_ms(p.created_at), tz_offset_min),
                    _local(p.last_inbound_at, tz_offset_min),
                )
            ]
            for p in people
        )

    # A bit at a time and beside the server's other work: a big download must not hold up
    # everyone else's chats.
    async for people in found.partitions():
        await asyncio.to_thread(write, people)
    return _csv_file(out.getvalue(), f"{_slug(project)}-contacts.csv")


@router.get(
    "/chats.csv",
    dependencies=[Depends(audited("Downloaded chats"))],
)
async def export_chats(
    days: int = Query(default=30, ge=1, le=365),
    tz_offset_min: int = Query(default=330, ge=-720, le=840),
    team: str | None = Query(default=None, pattern=r"^(none|\d{1,9})$"),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> Response:
    """One row per chat with any message in the last `days` days (for the Reports page)."""
    await room_to_count(db)
    since_ms = period_start_ms(int(time.time() * 1000), days, tz_offset_min)
    # The database adds up each chat: reading a busy year's messages here took too long, and
    # held up everyone else.
    in_period = (Message.project_id == project.id, Message.created_at_ms >= since_ms)
    from_customer = case((Message.role == "lead", Message.created_at_ms))
    chats = (
        select(
            Message.subscriber_id.label("sid"),
            func.min(Message.created_at_ms).label("first"),
            func.max(Message.created_at_ms).label("last"),
            func.count().label("total"),
            func.count(from_customer).label("customer"),
            func.min(from_customer).label("asked"),
        )
        .where(*in_period)
        .group_by(Message.subscriber_id)
        .cte("chats")
    )
    # The team's first reply after the customer first wrote.
    replies = (
        select(Message.subscriber_id.label("sid"), func.min(Message.created_at_ms).label("reply"))
        .join(chats, chats.c.sid == Message.subscriber_id)
        .where(*in_period, Message.role == "agent", Message.created_at_ms >= chats.c.asked)
        .group_by(Message.subscriber_id)
        .subquery()
    )
    wanted: list[Any] = [Lead.project_id == project.id, Lead.is_test.is_(False)]
    if team is not None:
        wanted.append(given_to_team(team, {t.id for t in await project_teams(db, project.id)}))
    found = await db.stream(
        select(
            Lead.first_name,
            Lead.username,
            Lead.email,
            Lead.channel,
            Lead.status,
            Lead.conversation_status,
            Lead.metadata_json["assigned_to"].as_string().label("assigned_to"),
            Lead.metadata_json["conversation_rating"].label("rating"),
            Lead.metadata_json["fields"].label("fields"),
            _tags_of_lead().label("tags"),
            chats,
            replies.c.reply,
        )
        .join(chats, chats.c.sid == Lead.subscriber_id)
        .outerjoin(replies, replies.c.sid == Lead.subscriber_id)
        .where(*wanted)
        .order_by(chats.c.last.desc(), chats.c.sid)
        .execution_options(yield_per=2000)
    )
    chat_fields = cf.definitions(project.custom_fields, "chat")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "Contact", "Username", "Email", "Channel", "Status", "Assigned to", "Tags",
        "First message", "Last message", "First reply (minutes)", "Messages",
        "Customer messages", "Rating (1-5)", "Rating comment",
        *[f["label"] for f in chat_fields],
    ])

    def write(rows: Any) -> None:
        for c in rows:
            rating, comment = _rating(c.rating)
            waited = c.reply is not None and c.asked is not None
            writer.writerow([
                _cell(v)
                for v in (
                    _name(c),
                    c.username or "",
                    c.email or "",
                    CHANNEL.get(c.channel, c.channel),
                    "Blocked" if c.status == "blocked" else c.conversation_status.title(),
                    c.assigned_to or "",
                    ", ".join(sorted(c.tags.split(TAG_SPLIT))) if c.tags else "",
                    _local(c.first, tz_offset_min),
                    _local(c.last, tz_offset_min),
                    round((c.reply - c.asked) / 60000, 1) if waited else "",
                    c.total,
                    c.customer,
                    rating,
                    comment,
                    *[cf.display(f, (c.fields or {}).get(f["id"])) for f in chat_fields],
                )
            ])

    async for rows in found.partitions():
        await asyncio.to_thread(write, rows)
    return _csv_file(out.getvalue(), f"{_slug(project)}-chats-last-{days}-days.csv")


def _file_url(attachment: Any) -> str | None:
    """The link of a file: Instagram's keep it one level deeper."""
    if not isinstance(attachment, dict):
        return None
    return attachment.get("url") or (attachment.get("payload") or {}).get("url")


@router.get(
    "/transcript/{subscriber_id}.txt",
    dependencies=[Depends(audited("Downloaded transcript"))],
)
async def export_transcript(
    subscriber_id: str,
    tz_offset_min: int = Query(default=330, ge=-720, le=840),
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_inbox_project),
) -> Response:
    """One chat as readable text. Internal notes are left out (they're for the team only)."""
    lead = await db.scalar(
        select(Lead).where(Lead.project_id == project.id, Lead.subscriber_id == subscriber_id)
    )
    if lead is None or not lead_visible(project, lead):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    chats = whole_chat(lead)
    customer = _name(lead)
    # In a chat that others were merged into, each message keeps the name it was written under.
    names = {
        p.subscriber_id: _name(p)
        for p in await db.execute(
            select(Lead.subscriber_id, Lead.first_name, Lead.username).where(
                Lead.project_id == project.id, Lead.subscriber_id.in_(chats)
            )
        )
        if p.first_name or p.username
    }
    sign = "+" if tz_offset_min >= 0 else "-"
    tz = f"UTC{sign}{abs(tz_offset_min) // 60:02d}:{abs(tz_offset_min) % 60:02d}"
    lines = [
        f"Chat with {customer} ({CHANNEL.get(lead.channel, lead.channel)}) - {project.name}",
        *([f"Email: {lead.email}"] if lead.email else []),
        f"Exported {_local(int(time.time() * 1000), tz_offset_min)} ({tz})",
        "",
    ]

    def write(msgs: Any) -> None:
        for m in msgs:
            if m.role == "lead":
                who = names.get(m.subscriber_id, customer)
            else:
                who = "Bot" if m.role == "bot" else (m.author or WHO.get(m.role, m.role))
            body = m.text or ""
            for a in m.attachments or []:
                url = _file_url(a)
                if url:
                    body += f"{chr(10) if body else ''}[{a.get('type') or 'file'}] {url}"
            lines.append(f"[{_local(m.created_at_ms, tz_offset_min)}] {who}: {body}")

    # A bit at a time, like the other downloads: a chat can go on for years.
    found = await db.stream(
        select(
            Message.subscriber_id,
            Message.role,
            Message.author,
            Message.text,
            Message.attachments,
            Message.created_at_ms,
        )
        .where(Message.project_id == project.id, Message.subscriber_id.in_(chats))
        .order_by(Message.created_at_ms, Message.id)
        .execution_options(yield_per=1000)
    )
    async for msgs in found.partitions():
        await asyncio.to_thread(write, msgs)
    safe = _ascii_slug(customer) or "visitor"
    filename = f"chat-{safe}.txt"
    return Response(
        content="\n".join(lines) + "\n",
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
