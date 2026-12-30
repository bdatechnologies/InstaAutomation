"""Project (workspace) management: create, rename, settings, Instagram disconnect."""

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_current_admin,
    get_current_user,
    get_project_manager,
    is_manager,
    load_project,
)
from app.api.routes.auth import CHAT_THEME_KEYS
from app.core.database import get_db
from app.core.live import tell_after_commit
from app.core.redis import get_redis
from app.models.help import HelpArticle
from app.models.knowledge import BotReplyLog
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project, new_widget_key, new_widget_secret
from app.models.setting import AppSetting
from app.models.team import ProjectMember
from app.services.audit import audited
from app.services.chat_access import SCOPE_MANAGER
from app.services.chat_settings import CHAT_EDITOR_KEYS, clean_chat_settings
from app.services.chatbot_rules import clean_chatbot_rules, merge_rules, rule_stats
from app.services.conversations import schedule_media_cleanup
from app.services.media.cleanup import delete_unused_media, forget_cached, project_media
from app.services.project_lock import lock_project
from app.services.tickets import clean_settings, ticket_settings

router = APIRouter(prefix="/api/projects", tags=["projects"])

MAX_WEBSITES = 200
_NEVER_EMPTY = (
    "name", "ai_chatbot", "ai_inbox", "ai_writing", "ai_system_prompt", "bot_threshold",
    "handoff_message",
)


class ChatEditorUpdate(BaseModel):
    widget_settings: dict[str, Any]


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Project name cannot be empty")
        return s


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    ig_token: str | None = Field(default=None, max_length=2000)
    ig_user_id: str | None = Field(default=None, max_length=64)
    ig_handle: str | None = Field(default=None, max_length=128)
    ai_chatbot: bool | None = None
    ai_inbox: bool | None = None
    ai_writing: bool | None = None
    ai_system_prompt: str | None = Field(default=None, max_length=20_000)
    bot_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    handoff_message: str | None = Field(default=None, max_length=4000)
    widget_origins: list[str] | None = Field(default=None, max_length=MAX_WEBSITES)
    # The websites this person's page showed, so one a teammate added meanwhile is kept.
    widget_origins_seen: list[str] | None = Field(default=None, max_length=MAX_WEBSITES)
    widget_settings: dict[str, Any] | None = None
    ticket_settings: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Project name cannot be empty")
        return s


def _normalize_origin(value: str) -> str:
    """Turn 'example.com' or 'https://example.com/page' into 'https://example.com'."""
    value = value.strip()
    if not value:
        return ""
    if "://" not in value:
        value = f"https://{value}"
    try:
        parts = urlsplit(value)
        port = parts.port
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        parts, port, host = None, None, ""
    if (
        parts is None
        or parts.scheme not in ("http", "https")
        or "@" in parts.netloc
        or not re.fullmatch(r"[\w-]+(\.[\w-]+)*", host)
        or len(host) > 253
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid website: {value[:100]}"
        )
    usual = {"http": 80, "https": 443}[parts.scheme]  # browsers never send the usual port
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != usual else "")


def _summary(p: Project) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "ig_connected": p.ig_connected,
        "ig_handle": p.ig_handle or "",
        "ai_chatbot": p.ai_chatbot,
        "ai_inbox": p.ai_inbox,
        "ai_writing": p.ai_writing,
    }


def _detail(p: Project) -> dict[str, Any]:
    return {
        **_summary(p),
        "ig_user_id": p.ig_user_id or "",
        "ai_system_prompt": p.ai_system_prompt,
        "bot_threshold": p.bot_threshold,
        "handoff_message": p.handoff_message,
        "widget_key": p.widget_key,
        "widget_secret": p.widget_secret,
        "widget_origins": p.widget_origins,
        "widget_settings": p.widget_settings,
        "ticket_settings": ticket_settings(p),
    }


async def _managed_ids(db: AsyncSession, user: dict[str, Any]) -> set[int] | None:
    """The projects a teammate is the manager of; None for an admin, who runs them all."""
    if user.get("role") == "admin":
        return None
    return set(
        (
            await db.scalars(
                select(ProjectMember.project_id).where(
                    ProjectMember.user_id == user["uid"], ProjectMember.scope == SCOPE_MANAGER
                )
            )
        ).all()
    )


@router.get("")
async def list_projects(
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    stmt = select(Project).order_by(Project.id)
    if user.get("role") == "agent":
        stmt = stmt.join(ProjectMember, ProjectMember.project_id == Project.id).where(
            ProjectMember.user_id == user["uid"]
        )
    projects = (await db.scalars(stmt)).all()
    managed = await _managed_ids(db, user)
    return [
        {
            **_summary(p),
            "can_manage": managed is None or p.id in managed,
            "team_chat_editor": bool((p.widget_settings or {}).get("team_chat_editor")),
            "banners_enabled": bool((p.widget_settings or {}).get("banners_enabled")),
        }
        for p in projects
    ]


OVERVIEW_DAYS = 7
DAY_MS = 24 * 60 * 60 * 1000


@router.get("/overview")
async def projects_overview(
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """Every project's health at a glance, for the Projects page (one query per number).
    A manager gets the projects they manage."""
    managed = await _managed_ids(db, user)
    if managed is not None and not managed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required"
        )
    since = int(time.time() * 1000) - OVERVIEW_DAYS * DAY_MS
    stmt = select(Project).order_by(Project.id)
    if managed is not None:
        stmt = stmt.where(Project.id.in_(managed))
    projects = (await db.scalars(stmt)).all()

    contacts = dict(
        (await db.execute(select(Lead.project_id, func.count()).group_by(Lead.project_id))).all()
    )
    # Same rule as the Overview page: open chats the bot handed to the team.
    needs_reply = dict(
        (
            await db.execute(
                select(Lead.project_id, func.count())
                .where(Lead.needs_human.is_(True), Lead.conversation_status == "open")
                .group_by(Lead.project_id)
            )
        ).all()
    )
    last_activity = dict(
        (
            await db.execute(
                select(Message.project_id, func.max(Message.created_at_ms)).group_by(
                    Message.project_id
                )
            )
        ).all()
    )
    web_visits = dict(
        (
            await db.execute(
                select(Message.project_id, func.count())
                .join(
                    Lead,
                    (Lead.project_id == Message.project_id)
                    & (Lead.subscriber_id == Message.subscriber_id),
                )
                .where(
                    Lead.channel == "web",
                    Message.role == "lead",
                    Message.created_at_ms >= since,
                )
                .group_by(Message.project_id)
            )
        ).all()
    )
    # Same counting as Bot health: every logged bot turn; "answer" is answered.
    replies: dict[int, list[int]] = {}
    for project_id, kind, count in (
        await db.execute(
            select(BotReplyLog.project_id, BotReplyLog.kind, func.count())
            .where(BotReplyLog.created_at_ms >= since)
            .group_by(BotReplyLog.project_id, BotReplyLog.kind)
        )
    ).all():
        totals = replies.setdefault(project_id, [0, 0])
        totals[1] += count
        if kind == "answer":
            totals[0] += count

    out: list[dict[str, Any]] = []
    for p in projects:
        answered, total = replies.get(p.id, [0, 0])
        settings = p.widget_settings or {}
        out.append(
            {
                **_summary(p),
                "contacts": int(contacts.get(p.id, 0)),
                "needs_reply": int(needs_reply.get(p.id, 0)),
                "answer_rate": round(answered / total * 100) if total else None,
                "last_activity_ms": last_activity.get(p.id),
                "website_live": bool(web_visits.get(p.id)),
                "website_set_up": bool(p.widget_origins),
                "avatar_url": settings.get("avatar_url") or "",
                "color": settings.get("color") or "",
            }
        )
    return out


@router.post(
    "", status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(audited("Created a project"))],
)
async def create_project(
    body: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_current_admin),
) -> dict[str, Any]:
    # AI starts off in the chatbot: the bot answers from the Knowledge until someone wants more.
    project = Project(name=body.name.strip(), ai_chatbot=False)
    db.add(project)
    tell_after_commit(db, "projects")
    await db.commit()
    await db.refresh(project)
    return _detail(project)


@router.get("/{project_id}")
async def get_project_detail(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    return _detail(await load_project(db, project_id))


@router.get("/{project_id}/chatbot-rule-stats")
async def get_chatbot_rule_stats(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, dict[str, Any]]:
    """For each chatbot rule: times it fired in the last 30 days, and when it last fired."""
    project = await load_project(db, project_id)
    return await rule_stats(db, project.id, int(time.time() * 1000))


async def _load_chat_editor_project(
    db: AsyncSession, project_id: int, user: dict[str, Any]
) -> Project:
    project = await load_project(db, project_id)
    if not await is_manager(db, user, project.id):
        assigned = await db.scalar(
            select(ProjectMember.project_id).where(
                ProjectMember.user_id == user["uid"],
                ProjectMember.project_id == project.id,
            )
        )
        if assigned is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not assigned to this project",
            )
        if not bool((project.widget_settings or {}).get("team_chat_editor")):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Chat Editor access is restricted to admins",
            )
    return project


def _chat_editor_detail(p: Project) -> dict[str, Any]:
    ws = p.widget_settings or {}
    return {
        **_summary(p),
        "widget_key": p.widget_key,
        "widget_settings": {
            k: v for k, v in ws.items() if k in CHAT_EDITOR_KEYS or k == "team_chat_editor"
        },
        "ticket_settings": ticket_settings(p),  # the hours, for "We're back tomorrow at 10 am"
    }


@router.get("/{project_id}/chat-editor")
async def get_chat_editor(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return _chat_editor_detail(await _load_chat_editor_project(db, project_id, user))


@router.get("/{project_id}/chat-editor/help-articles")
async def chat_editor_help_articles(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Public articles the widget can show (Help tab count, suggested-article choices)."""
    project = await _load_chat_editor_project(db, project_id, user)
    rows = (
        await db.execute(
            select(HelpArticle.id, HelpArticle.published_title, HelpArticle.signed_in_only)
            .where(
                HelpArticle.project_id == project.id,
                HelpArticle.internal.is_(False),
                HelpArticle.published_body_html.is_not(None),
            )
            .order_by(HelpArticle.position, HelpArticle.id)
        )
    ).all()
    # Suggested articles show to every visitor, so signed-in-only ones can't be picked.
    articles = [{"id": int(i), "title": str(t or "")} for i, t, signed in rows if not signed]
    return {"published": len(rows), "articles": articles}


@router.patch(
    "/{project_id}/chat-editor",
    dependencies=[Depends(audited("Changed the chatbot", merge=True))],
)
async def update_chat_editor(
    project_id: int,
    body: ChatEditorUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    project = await _load_chat_editor_project(db, project_id, user)
    changes = clean_chat_settings(body.widget_settings, CHAT_EDITOR_KEYS)
    if user.get("role") == "admin" and "team_chat_editor" in body.widget_settings:
        changes["team_chat_editor"] = bool(body.widget_settings["team_chat_editor"])
    await lock_project(db, project)  # a teammate may be saving something else right now
    merged = {**(project.widget_settings or {}), **changes}
    project.widget_settings = merged
    await db.commit()
    return _chat_editor_detail(project)


@router.patch(
    "/{project_id}",
    dependencies=[Depends(audited("Changed project settings", merge=True))],
)
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    project = await load_project(db, project_id)
    data = body.model_dump(exclude_unset=True)
    for key in _NEVER_EMPTY:
        if key in data and data[key] is None:
            del data[key]
    await lock_project(db, project)  # a teammate may be saving something else right now

    ig_fields: dict[str, str | None] = {
        key: (data.pop(key) or "").strip() or None
        for key in ("ig_token", "ig_user_id", "ig_handle")
        if key in data
    }
    if ig_fields.get("ig_user_id"):
        clash = await db.scalar(
            select(Project).where(
                Project.ig_user_id == ig_fields["ig_user_id"], Project.id != project.id
            )
        )
        if clash is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This Instagram account is already connected to "
                + (f"project {clash.name}" if _admin.get("role") == "admin" else "another project"),
            )
    for ig_key, ig_value in ig_fields.items():
        setattr(project, ig_key, ig_value)
    if "widget_origins" in data:
        origins = [o for o in map(_normalize_origin, data.pop("widget_origins") or []) if o]
        seen_sites = data.pop("widget_origins_seen", None)
        if seen_sites is not None:
            # Only what this person changed: a website a teammate just added stays.
            now = project.widget_origins or []
            origins = [o for o in origins if o in now or o not in seen_sites] + [
                o for o in now if o not in seen_sites
            ]
        project.widget_origins = list(dict.fromkeys(origins))[:MAX_WEBSITES]
    data.pop("widget_origins_seen", None)
    if "name" in data:
        project.name = data.pop("name").strip()
    if "ticket_settings" in data:
        try:
            project.ticket_settings = clean_settings(
                {**ticket_settings(project), **(data.pop("ticket_settings") or {})}
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if "widget_settings" in data and isinstance(data["widget_settings"], dict):
        sent = data["widget_settings"]
        ws = {**(project.widget_settings or {}), **clean_chat_settings(sent)}
        # (Updates have their own page: an older copy sent along here doesn't undo it.)
        if "chatbot_rules" in sent:
            rules = clean_chatbot_rules(sent["chatbot_rules"])
            if isinstance(seen := sent.get("chatbot_rules_seen"), list):
                # Only what this person changed: a rule a teammate just saved stays.
                rules = merge_rules(
                    clean_chatbot_rules(ws.get("chatbot_rules")), clean_chatbot_rules(seen), rules
                )
            ws["chatbot_rules"] = rules
        ws.pop("sla_settings", None)  # retired: replaced by the overdue alert
        data["widget_settings"] = ws
    for key, value in data.items():
        setattr(project, key, value.strip() if isinstance(value, str) else value)

    tell_after_commit(db, "projects")
    await db.commit()
    return _detail(project)


async def _clear_project_redis(project_id: int) -> None:
    """Remove all Redis keys scoped to a deleted project."""
    try:
        redis = get_redis()
        for pattern in (f"instaflow:{project_id}:*", f"instaflow:email:bot:{project_id}*"):
            batch: list[str] = []
            async for key in redis.scan_iter(match=pattern, count=200):
                batch.append(key)
                if len(batch) >= 200:
                    await redis.delete(*batch)
                    batch.clear()
            if batch:
                await redis.delete(*batch)
    except Exception:
        pass


@router.delete(
    "/{project_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(audited("Deleted a project"))],
)
async def delete_project(
    project_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_current_admin),
) -> None:
    project = await load_project(db, project_id)
    if int(await db.scalar(select(func.count()).select_from(Project)) or 0) <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="You can't delete the last project"
        )
    media, mids = await project_media(db, project)
    await forget_cached(db, mids)
    await db.delete(project)
    themes = CHAT_THEME_KEYS.format(project_id=project_id)
    await db.execute(delete(AppSetting).where(AppSetting.key.startswith(themes, autoescape=True)))
    tell_after_commit(db, "projects")
    await db.commit()
    await _clear_project_redis(project_id)
    arq = getattr(request.app.state, "arq", None)
    if arq is not None:
        await schedule_media_cleanup(arq, media)
    elif media:
        await delete_unused_media(db, media)


@router.post(
    "/{project_id}/disconnect-instagram",
    dependencies=[Depends(audited("Disconnected Instagram"))],
)
async def disconnect_instagram(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    project = await load_project(db, project_id)
    project.ig_token = project.ig_user_id = project.ig_page_id = project.ig_handle = None
    project.comments_watermark = 0
    tell_after_commit(db, "projects")
    await db.commit()
    return _detail(project)


CHANNEL_STAT_KEYS = ("instagram", "whatsapp", "telegram", "web", "email")
_STAT_RANGES = {"24h": (24, 3_600_000), "7d": (7, 86_400_000), "30d": (30, 86_400_000)}


@router.get("/{project_id}/channel-stats")
async def channel_stats(
    project_id: int,
    range_: str = Query(default="24h", alias="range", pattern="^(24h|7d|30d)$"),
    tz_offset_min: int = Query(default=0, ge=-840, le=840),
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    """Messages per channel over time for the Channels page's live graphs.

    24h is hourly, 7d/30d daily. tz_offset_min is the browser's minutes east of UTC, so day
    buckets start at the admin's local midnight. "received" is customer messages, "replied"
    is bot plus team replies. "chats" is chats with a customer message in the range;
    "chats_answered" is those that got a bot or team reply after it.
    """
    await load_project(db, project_id)
    redis, key = get_redis(), f"instaflow:{project_id}:channel-stats:{range_}:{tz_offset_min}"
    # Counting a busy month takes a moment. Then the answer is shared for a few seconds, so a
    # whole team with this page open doesn't count the same messages again and again.
    async with _counting.setdefault(key, asyncio.Lock()):
        if kept := await redis.get(key):
            return dict(json.loads(kept))
        began = time.monotonic()
        stats = await _count_channels(db, project_id, range_, tz_offset_min)
        took = time.monotonic() - began
        if took > 0.2:
            await redis.set(key, json.dumps(stats), ex=min(30, round(took * 40)))
    return stats


# One count at a time for each graph. (Forgotten once nobody is waiting for it.)
_counting: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def _count_channels(
    db: AsyncSession, project_id: int, range_: str, tz_offset_min: int
) -> dict[str, Any]:
    count, step = _STAT_RANGES[range_]
    offset = tz_offset_min * 60_000
    now_ms = int(time.time() * 1000)
    # Bucket starts in local time; the last bucket holds "now".
    last_start = (now_ms + offset) // step * step - offset
    first_start = last_start - (count - 1) * step
    starts = [first_start + i * step for i in range(count)]

    def empty() -> dict[str, Any]:
        return {
            "received": [0] * count,
            "replied": [0] * count,
            "total_received": 0,
            "total_replied": 0,
            "chats": 0,
            "chats_answered": 0,
        }

    channels: dict[str, dict[str, Any]] = {key: empty() for key in CHANNEL_STAT_KEYS}
    asked = Message.role == "lead"
    replied = Message.role.in_(("bot", "agent"))
    # Counted by the database: a busy project has hundreds of thousands of messages a month.
    per_chat = (
        select(
            Lead.channel.label("channel"),
            func.min(case((asked, Message.created_at_ms))).label("first_ask"),
            func.max(case((replied, Message.created_at_ms))).label("last_reply"),
        )
        .join(
            Lead,
            (Lead.project_id == Message.project_id)
            & (Lead.subscriber_id == Message.subscriber_id),
        )
        .where(
            Message.project_id == project_id,
            Lead.is_test.is_(False),
            Message.created_at_ms >= first_start,
            Message.created_at_ms < first_start + count * step,
        )
    )
    bucket = ((Message.created_at_ms - first_start) // step).label("bucket")
    for channel, idx, got, sent in await db.execute(
        per_chat.with_only_columns(
            Lead.channel, bucket, func.count(case((asked, 1))), func.count(case((replied, 1)))
        ).group_by(Lead.channel, bucket)
    ):
        if (stats := channels.get(channel or "")) is None:
            continue
        stats["received"][int(idx)] = got
        stats["replied"][int(idx)] = sent
        stats["total_received"] += got
        stats["total_replied"] += sent
    chats = per_chat.group_by(Lead.channel, Message.subscriber_id).subquery()
    for channel, total, answered in await db.execute(
        select(
            chats.c.channel,
            func.count(chats.c.first_ask),
            func.count(case((chats.c.last_reply >= chats.c.first_ask, 1))),
        ).group_by(chats.c.channel)
    ):
        if (stats := channels.get(channel or "")) is not None:
            stats["chats"], stats["chats_answered"] = total, answered
    return {
        "range": range_,
        "step_ms": step,
        "starts": starts,
        "now_ms": now_ms,
        "channels": channels,
    }


@router.get("/{project_id}/instagram-stats")
async def instagram_stats(
    project_id: int,
    days: int = Query(default=30, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    """Daily sent/received Instagram message counts for the Channels page sparkline."""
    await load_project(db, project_id)
    now_ms = int(time.time() * 1000)
    since_ms = now_ms - (days - 1) * 86_400_000
    end_day = datetime.fromtimestamp(now_ms / 1000, UTC).date()
    start_day = end_day - timedelta(days=days - 1)

    buckets: dict[str, dict[str, Any]] = {}
    cur = start_day
    while cur <= end_day:
        key = cur.isoformat()
        buckets[key] = {
            "date": key,
            "label": cur.strftime("%b %d").replace(" 0", " "),
            "sent": 0,
            "received": 0,
        }
        cur += timedelta(days=1)

    asked = Message.role == "lead"
    replied = Message.role.in_(("bot", "agent"))
    day = (Message.created_at_ms // DAY_MS).label("day")
    total_sent = 0
    total_received = 0
    for number, sent, got in await db.execute(
        select(day, func.count(case((replied, 1))), func.count(case((asked, 1))))
        .join(
            Lead,
            (Lead.project_id == Message.project_id)
            & (Lead.subscriber_id == Message.subscriber_id),
        )
        .where(
            Message.project_id == project_id,
            Lead.channel == "instagram",
            Lead.is_test.is_(False),
            Message.created_at_ms >= since_ms,
        )
        .group_by(day)
    ):
        key = datetime.fromtimestamp(int(number) * DAY_MS / 1000, UTC).date().isoformat()
        if key not in buckets:
            continue
        buckets[key]["sent"], buckets[key]["received"] = sent, got
        total_sent += sent
        total_received += got

    return {
        "days": days,
        "total_sent": total_sent,
        "total_received": total_received,
        "daily": list(buckets.values()),
    }


@router.post(
    "/{project_id}/widget-key",
    dependencies=[Depends(audited("Made a new widget key"))],
)
async def regenerate_widget_key(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    project = await load_project(db, project_id)
    project.widget_key = new_widget_key()
    await db.commit()
    return _detail(project)


@router.post(
    "/{project_id}/widget-secret",
    dependencies=[Depends(audited("Made a new widget secret"))],
)
async def regenerate_widget_secret(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    _admin: dict[str, str] = Depends(get_project_manager),
) -> dict[str, Any]:
    project = await load_project(db, project_id)
    project.widget_secret = new_widget_secret()
    await db.commit()
    return _detail(project)
