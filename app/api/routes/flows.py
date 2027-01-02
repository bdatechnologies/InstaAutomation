"""CRUD & Publish endpoints for visual automation flows."""

import json
import time
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.deps import get_project
from app.core.database import get_db
from app.core.redis import get_redis
from app.models.flow import Flow, FlowStart
from app.models.inbox_team import InboxTeam
from app.models.knowledge import KnowledgeItem
from app.models.lead import LeadTag
from app.models.project import Project
from app.models.team import TeamUser
from app.services import custom_fields
from app.services.audit import audited
from app.services.flow.chat import CHANNELS, CHAT_TRIGGERS, flow_channels, picked_channels
from app.services.flow.dryrun import DryRun
from app.services.flow.graph import clean_graph, endless
from app.services.flow.history import runs
from app.services.flow.templates import BY_ID, TEMPLATES, unfilled
from app.services.media.cleanup import files_in, schedule_media_cleanup
from app.services.notifications import project_usernames
from app.services.tickets import CATEGORIES, ticket_settings

router = APIRouter(prefix="/api/flows", tags=["flows"])


Trigger = Literal[
    "message_contains", "first_message", "ticket_raised",
    "comment", "dm_keyword", "story_reply", "story_mention", "welcome",
]  # fmt: skip
PublicReply = Annotated[str, Field(max_length=2200)]


class FlowCreate(BaseModel):
    """Create a new automation flow."""

    name: str = Field(min_length=1, max_length=256)
    trigger_type: Trigger = "comment"
    keyword: str | None = Field(default=None, max_length=512)
    media_id: str | None = Field(default=None, max_length=128)
    public_replies: list[PublicReply] = Field(default=[], max_length=50)
    draft_graph: dict[str, Any] = {}
    channels: list[str] = []  # for chat triggers; needed before publishing
    template: str | None = None  # start as a copy of a ready-made one


class FlowUpdate(BaseModel):
    """Update an existing flow draft or metadata."""

    name: str | None = Field(default=None, min_length=1, max_length=256)
    trigger_type: Trigger | None = None
    keyword: str | None = Field(default=None, max_length=512)
    media_id: str | None = Field(default=None, max_length=128)
    public_replies: list[PublicReply] | None = Field(default=None, max_length=50)
    enabled: bool | None = None
    draft_graph: dict[str, Any] | None = None
    # `rev` of the draft this person was editing, so a teammate's newer one isn't overwritten.
    seen_rev: int | None = None


# What starts an automation. While it is live these are used by every message, so a draft keeps
# its own (in `draft_graph["settings"]`) until Publish.
SETTINGS = ("trigger_type", "keyword", "media_id", "public_replies")
NEEDS_WORDS = ("message_contains", "comment", "dm_keyword")
CLASH = "Someone else saved this automation while you were editing it."


def _settings(flow: Flow) -> dict[str, Any]:
    live = {key: getattr(flow, key) for key in SETTINGS}
    return {**live, **((flow.draft_graph or {}).get("settings") or {})}


def _cards(graph: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (graph or {}).items() if k not in ("settings", "rev")}


def _rev(flow: Flow) -> int:
    return int((flow.draft_graph or {}).get("rev") or 0)


def _checked(graph: dict[str, Any]) -> dict[str, Any]:
    try:
        return clean_graph(graph)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


async def _locked(
    db: AsyncSession, project: Project, flow_id: int, seen_rev: int | None
) -> Flow:
    """The automation, held until the commit, if it's still the version this person saw."""
    flow = await db.scalar(
        select(Flow)
        .where(Flow.id == flow_id, Flow.project_id == project.id)
        .with_for_update(key_share=True)
    )
    if flow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found")
    if seen_rev is not None and seen_rev != _rev(flow):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=CLASH)
    return flow


FRESH_SECONDS = 60


async def _run_counts(db: AsyncSession, project_id: int, ids: list[int]) -> dict[int, int]:
    """How many people went through each. Counting years of them takes a while, so then the
    counts are kept for a minute, and only one person's page does the counting."""
    redis, key = get_redis(), f"instaflow:{project_id}:flow-runs"
    kept = json.loads(await redis.get(key) or "null")
    if kept is not None and not await redis.set(f"{key}:due", 1, nx=True, ex=FRESH_SECONDS):
        return {int(i): n for i, n in kept.items()}
    began = time.monotonic()
    rows = await db.execute(
        select(FlowStart.flow_id, func.count())
        .where(FlowStart.flow_id.in_(ids))
        .group_by(FlowStart.flow_id)
    )
    counts = {flow_id: count for flow_id, count in rows.all()}
    if time.monotonic() - began > 0.1:
        await redis.set(key, json.dumps(counts), ex=7 * 24 * 3600)
        await redis.set(f"{key}:due", 1, ex=FRESH_SECONDS)
    else:
        await redis.delete(key)
    return counts


@router.get("")
async def list_flows(
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> list[dict[str, Any]]:
    """List all automation flows with how many people went through each."""
    flows = list(
        (
            await db.scalars(
                select(Flow)
                .where(Flow.project_id == project.id)
                .order_by(Flow.id.desc())
                .options(defer(Flow.draft_graph), defer(Flow.published_graph))
            )
        ).all()
    )
    about = [(f.id, f.updated_at) for f in flows]
    runs = await _run_counts(db, project.id, [i for i, _ in about]) if about else {}
    picked = await picked_channels(db, dict(about))
    result: list[dict[str, Any]] = []
    for f in flows:
        result.append(
            {
                "id": f.id,
                "name": f.name,
                "trigger_type": f.trigger_type,
                "keyword": f.keyword,
                "channels": flow_channels(f.trigger_type, f.status, picked.get(f.id)),
                "media_id": f.media_id,
                "public_replies": f.public_replies,
                "enabled": f.enabled,
                "status": f.status,
                "runs": runs.get(f.id, 0),
                "updated_at": f.updated_at.isoformat(),
            }
        )
    return result


@router.get("/options")
async def flow_options(
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """What the editor's dropdowns offer: people, teams, tags, contact fields, categories."""
    usernames = await project_usernames(db, project.id)
    users = (await db.scalars(select(TeamUser).where(TeamUser.username.in_(usernames)))).all()
    names = {u.username: u.display_name for u in users}
    teams = (
        await db.scalars(
            select(InboxTeam).where(InboxTeam.project_id == project.id).order_by(InboxTeam.name)
        )
    ).all()
    tags = (
        await db.scalars(
            select(LeadTag.tag)
            .where(LeadTag.project_id == project.id)
            .group_by(LeadTag.tag)
            .order_by(func.count().desc(), LeadTag.tag)
            .limit(100)
        )
    ).all()
    return {
        "people": [{"username": u, "name": names.get(u) or "Admin"} for u in usernames],
        "teams": [{"id": t.id, "name": t.name} for t in teams],
        "tags": list(tags),
        "fields": [
            {"id": x["id"], "label": x["label"]}
            for x in custom_fields.definitions(project.custom_fields, "chat")
        ],
        "categories": list(CATEGORIES),
    }


@router.get("/templates")
async def flow_templates(
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> list[dict[str, Any]]:
    """Ready-made automations, and what this project must set up before each is useful."""
    has_answers = await db.scalar(
        select(KnowledgeItem.id).where(KnowledgeItem.project_id == project.id).limit(1)
    )
    ready = {
        "hours": bool(ticket_settings(project)["hours_enabled"]),
        "knowledge": has_answers is not None,
    }
    return [
        {
            "id": t.id,
            "name": t.name,
            "about": t.about,
            "icon": t.icon,
            "channels": list(t.channels),
            "needs": [n for n in t.needs if not ready[n]],
        }
        for t in TEMPLATES
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_flow(
    body: FlowCreate,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Create a draft: a copy of a template, or a default Trigger + Message."""
    if body.template is not None:
        template = BY_ID.get(body.template)
        if template is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Template not found"
            )
        body.trigger_type = cast(Trigger, template.trigger)
        body.keyword = template.keyword
        body.public_replies = list(template.public_replies)
        body.draft_graph = template.graph(body.channels)
    first_message: dict[str, Any] = {
        "text": "Hey {{first_name}}! Here is the link you requested:",
        "buttons": [{"id": "btn-1", "title": "Open Link", "url": "https://example.com"}],
    }
    if body.trigger_type in CHAT_TRIGGERS:
        first_message = {"text": "Hi {{first_name}}! How can we help?", "buttons": []}
    default_graph = body.draft_graph or {
        "nodes": [
            {
                "id": "trigger",
                "type": "trigger",
                "position": {"x": 100, "y": 150},
                "data": {
                    "triggerType": body.trigger_type,
                    "keyword": body.keyword or "",
                    "channels": [c for c in CHANNELS if c in body.channels],
                },
            },
            {
                "id": "msg-1",
                "type": "message",
                "position": {"x": 420, "y": 150},
                "data": first_message,
            },
        ],
        "edges": [
            {"id": "e-trigger-msg1", "source": "trigger", "sourceHandle": "next", "target": "msg-1"}
        ],
    }

    default_graph = _checked(default_graph)
    flow = Flow(
        project_id=project.id,
        name=body.name.strip() or "New automation",
        trigger_type=body.trigger_type,
        keyword=body.keyword,
        media_id=body.media_id,
        public_replies=body.public_replies,
        status="draft",
        draft_graph=default_graph,
        published_graph={},
    )
    db.add(flow)
    await db.commit()
    await db.refresh(flow)
    return {"id": flow.id, "name": flow.name, "status": flow.status}


@router.get("/{flow_id}")
async def get_flow(
    flow_id: int,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Return full flow details including visual node graph."""
    flow = await db.scalar(
        select(Flow).where(Flow.id == flow_id, Flow.project_id == project.id)
    )
    if flow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found")
    return {
        "id": flow.id,
        "name": flow.name,
        **_settings(flow),
        "live": {key: getattr(flow, key) for key in SETTINGS},
        "enabled": flow.enabled,
        "status": flow.status,
        "rev": _rev(flow),
        "draft_graph": _cards(flow.draft_graph),
        "published_graph": flow.published_graph,
    }


@router.patch("/{flow_id}")
async def update_flow(
    flow_id: int,
    body: FlowUpdate,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Save the draft. While an automation is live, what starts it changes only on Publish."""
    cards = _checked(body.draft_graph) if body.draft_graph is not None else None
    flow = await _locked(db, project, flow_id, body.seen_rev)
    if body.name is not None and body.name.strip():
        flow.name = body.name.strip()
    if body.enabled is not None:
        flow.enabled = body.enabled
    changed = {k: v for k in SETTINGS if (v := getattr(body, k)) is not None}
    if "media_id" in changed:
        changed["media_id"] = changed["media_id"] or None  # emptied: any post
    if changed or cards is not None:
        settings = {**_settings(flow), **changed}
        draft = {**(cards if cards is not None else _cards(flow.draft_graph))}
        if flow.status == "published":
            draft["settings"] = settings
        else:
            for key, value in settings.items():
                setattr(flow, key, value)
        flow.draft_graph = {**draft, "rev": _rev(flow) + 1}
    await db.commit()
    return {"status": "saved", "rev": _rev(flow)}


@router.post("/{flow_id}/publish")
async def publish_flow(
    flow_id: int,
    seen_rev: int | None = None,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Copy draft_graph into published_graph and activate the flow."""
    flow = await _locked(db, project, flow_id, seen_rev)
    cards = _checked(_cards(flow.draft_graph))
    settings = _settings(flow)
    trigger = next((n for n in cards["nodes"] if n.get("type") == "trigger"), None) or {}
    if settings["trigger_type"] in CHAT_TRIGGERS and not (trigger.get("data") or {}).get("channels"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Pick at least one channel first"
        )

    words = str(settings["keyword"] or "").split(",")
    if settings["trigger_type"] in NEEDS_WORDS and not any(w.strip() for w in words):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Add the words to look for on the Trigger card, or it would never start. "
            "Use * for any message.",
        )
    if endless(cards):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Some steps go round in a circle with nothing to stop them, so a customer "
            "would get messages without end. Remove one of the lines, or put a question or a "
            "Check in between.",
        )
    if missing := unfilled(cards):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Replace {missing} with your own text"
        )

    for key, value in settings.items():
        setattr(flow, key, value)
    flow.draft_graph = {**cards, "rev": _rev(flow)}
    flow.published_graph = cards
    flow.status = "published"
    flow.enabled = True
    await db.commit()
    return {"status": "published"}


class TestInput(BaseModel):
    kind: Literal["text", "skip"] = "text"  # skip: let the Wait or the question's time run out
    text: str = Field(default="", max_length=2000)


class FlowTest(BaseModel):
    """The editor's current cards (saved or not) and everything the tester did so far."""

    graph: dict[str, Any]
    trigger_type: Trigger
    keyword: str | None = Field(default=None, max_length=512)
    channel: str = Field(default="web", max_length=20)
    seed: int = 0
    inputs: list[TestInput] = Field(min_length=1, max_length=60)
    # Knowledge answers from earlier in this test, so each is looked up only once.
    known: dict[str, dict[str, Any]] = {}


@router.post("/test")
async def test_flow(
    body: FlowTest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Walk through an automation with a made-up person. Sends, saves and changes nothing."""
    known = dict(body.known)

    async def _answer(question: str, use_ai: bool) -> dict[str, Any]:
        key = f"{int(use_ai)}:{question}"
        if key not in known:
            pool = getattr(request.app.state, "arq", None)
            job = (
                await pool.enqueue_job("test_flow_answer", project.id, question, use_ai)
                if pool is not None
                else None
            )
            try:
                if job is None:
                    raise TimeoutError
                known[key] = await job.result(timeout=30)
            except TimeoutError as exc:
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail="Knowledge took too long to answer. Try again in a minute.",
                ) from exc
        return known[key]

    run = DryRun(
        db, project, _checked(body.graph),
        trigger=body.trigger_type, keyword=body.keyword,
        channel=body.channel if body.trigger_type in CHAT_TRIGGERS else "instagram",
        seed=body.seed, answer=_answer,
    )
    result = await run.play([i.model_dump() for i in body.inputs])
    return {**result, "known": known}


@router.get("/{flow_id}/history")
async def flow_history(
    flow_id: int,
    before: int | None = None,
    problems: bool = False,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> dict[str, Any]:
    """Who this automation ran for and what it did, newest first."""
    flow = await db.scalar(
        select(Flow).where(Flow.id == flow_id, Flow.project_id == project.id)
    )
    if flow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found")
    return await runs(db, flow, before=before, problems=problems)


@router.delete(
    "/{flow_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(audited("Deleted an automation"))],
)
async def delete_flow(
    flow_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    project: Project = Depends(get_project),
) -> None:
    """Delete an automation flow."""
    flow = await db.scalar(
        select(Flow).where(Flow.id == flow_id, Flow.project_id == project.id)
    )
    if flow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found")
    media = files_in(flow.draft_graph, flow.published_graph)
    await db.delete(flow)
    await db.commit()
    await schedule_media_cleanup(getattr(request.app.state, "arq", None), media)
