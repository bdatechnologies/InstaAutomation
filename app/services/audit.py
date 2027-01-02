"""Keeps the Activity list: add `dependencies=[Depends(audited("Deleted a teammate"))]` to a
route and a line is saved each time it succeeds. `audit_note("Priya")` inside the route says
who or what it was about."""

import csv
import io
import logging
import time
from collections import Counter
from collections.abc import AsyncGenerator, Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, Request
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.client_ip import client_ip
from app.core.config import get_settings
from app.core.database import get_db
from app.models.audit import AuditLog
from app.models.project import Project
from app.models.team import ProjectMember, TeamUser
from app.services.chat_access import SCOPE_MANAGER

logger = logging.getLogger(__name__)
KEEP_MS = 180 * 24 * 60 * 60 * 1000
MAX_EXPORT_ROWS = 50_000
_note: ContextVar[dict[str, str] | None] = ContextVar("audit_note", default=None)

ROLE_LABELS: dict[str, str] = {
    "main_admin": "Main admin",
    "admin": "Admin",
    "pm": "Project manager",
    "agent": "Agent",
    "system": "System",
    "unknown": "Former user",
}
ROLE_ORDER = ("main_admin", "admin", "pm", "agent", "system", "unknown")
CATEGORIES = ("changes", "deletes", "team", "exports", "signins", "other")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def classify_action(action: str) -> tuple[str, str]:
    """Return `(category, severity)` for a recorded audit action string."""
    low = (action or "").strip().lower()

    if low.startswith("downloaded"):
        category = "exports"
    elif "teammate" in low or "password link" in low:
        category = "team"
    elif low.startswith(("deleted", "disconnected", "removed")):
        category = "deletes"
    elif any(
        tok in low
        for tok in (
            "signed in",
            "signed out",
            "locked for",
            "backup code",
            "password",
            "phone code",
            "recovery email",
        )
    ):
        category = "signins"
    elif low.startswith(("created", "changed", "connected", "saved", "made a new", "started linking")):
        category = "changes"
    else:
        category = "other"

    if (
        low.startswith(("deleted", "removed "))
        or "locked for" in low
    ):
        severity = "danger"
    elif low.startswith(
        (
            "disconnected",
            "turned off",
            "made a new widget",
            "used a backup code",
            "changed their password",
            "sent a password link",
            "made new backup codes",
            "set a password",
            "set the recovery email",
        )
    ):
        severity = "warn"
    else:
        severity = "info"

    return category, severity


def csv_safe(value: Any) -> str:
    """Neutralize spreadsheet formula injection by prefixing risky leading characters."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


async def load_actor_directory(db: AsyncSession) -> dict[str, tuple[str, str]]:
    """Map lowercased username -> `(role, display_name)` from current repo role tables."""
    directory: dict[str, tuple[str, str]] = {}

    admin_uname = get_settings().ADMIN_USERNAME
    if admin_uname:
        directory[admin_uname.lower()] = ("main_admin", admin_uname)

    directory["meta"] = ("system", "Meta")

    manager_ids = set(
        (
            await db.scalars(
                select(ProjectMember.user_id).where(ProjectMember.scope == SCOPE_MANAGER)
            )
        ).all()
    )
    users = (
        await db.execute(select(TeamUser.id, TeamUser.username, TeamUser.display_name, TeamUser.is_admin))
    ).all()
    for uid, username, display_name, is_admin in users:
        if is_admin:
            role = "admin"
        elif uid in manager_ids:
            role = "pm"
        else:
            role = "agent"
        directory[username.lower()] = (role, display_name or username)

    return directory


def enrich_entry(row: AuditLog, directory: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """Convert an `AuditLog` ORM row into the enriched API payload dict."""
    uname_low = (row.username or "").lower()
    if uname_low in directory:
        role, display_name = directory[uname_low]
    else:
        role, display_name = "unknown", row.username

    category, severity = classify_action(row.action)
    return {
        "id": row.id,
        "at_ms": row.created_at_ms,
        "username": row.username,
        "display_name": display_name,
        "role": role,
        "role_label": ROLE_LABELS.get(role, "Former user"),
        "category": category,
        "severity": severity,
        "action": row.action,
        "detail": row.detail,
        "project": row.project,
        "ip": row.ip,
    }


def _matches_time(row: AuditLog, from_ms: int | None, to_ms: int | None) -> bool:
    if from_ms is not None and row.created_at_ms < from_ms:
        return False
    if to_ms is not None and row.created_at_ms > to_ms:
        return False
    return True


def _matches_query(entry: dict[str, Any], needle: str) -> bool:
    if not needle:
        return True
    haystack = " ".join(
        str(entry.get(k) or "")
        for k in ("action", "detail", "username", "display_name", "project", "ip")
    ).lower()
    return needle in haystack


def _resolve_window(
    days: int | None, from_ms: int | None, to_ms: int | None
) -> tuple[int | None, int | None]:
    if from_ms is not None or to_ms is not None:
        return from_ms, to_ms
    if days is not None:
        now_ms = int(time.time() * 1000)
        return now_ms - days * 24 * 60 * 60 * 1000, None
    return None, None


async def query_feed(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    role: str | None = None,
    username: str | None = None,
    project: str | None = None,
    days: int | None = None,
    from_ms: int | None = None,
    to_ms: int | None = None,
    before: int | None = None,
    limit: int = 50,
    paginate: bool = True,
) -> dict[str, Any]:
    """Query enriched activity rows, server-side counts, and 180-day facets."""
    directory = await load_actor_directory(db)
    rows = (await db.scalars(select(AuditLog).order_by(AuditLog.id.desc()))).all()

    eff_from, eff_to = _resolve_window(days, from_ms, to_ms)
    needle = (q or "").strip().lower()
    cat_filter = (category or "all").strip().lower()
    role_filter = (role or "all").strip().lower()
    user_filter = (username or "").strip().lower()
    proj_filter = (project or "").strip()

    # Facets across all retained rows (up to 180 days)
    role_counts: Counter[str] = Counter()
    people_counts: Counter[str] = Counter()
    people_meta: dict[str, dict[str, str]] = {}
    project_counts: Counter[str] = Counter()

    # Counts after time/search/role/username/project filters, BEFORE category filter
    cat_counts: Counter[str] = Counter()
    danger_count = 0
    warn_count = 0
    matched: list[dict[str, Any]] = []

    for row in rows:
        entry = enrich_entry(row, directory)

        # Update global facets
        role_counts[entry["role"]] += 1
        u_key = entry["username"].lower()
        people_counts[u_key] += 1
        if u_key not in people_meta:
            people_meta[u_key] = {
                "username": entry["username"],
                "display_name": entry["display_name"],
                "role": entry["role"],
                "role_label": entry["role_label"],
            }
        if entry["project"]:
            project_counts[entry["project"]] += 1

        # Apply non-category filters
        if not _matches_time(row, eff_from, eff_to):
            continue
        if role_filter and role_filter != "all" and entry["role"] != role_filter:
            continue
        if user_filter and entry["username"].lower() != user_filter:
            continue
        if proj_filter and entry["project"] != proj_filter:
            continue
        if not _matches_query(entry, needle):
            continue

        cat_counts[entry["category"]] += 1
        if entry["severity"] == "danger":
            danger_count += 1
        elif entry["severity"] == "warn":
            warn_count += 1

        if cat_filter and cat_filter != "all" and entry["category"] != cat_filter:
            continue
        matched.append(entry)

    total_matched = len(matched)

    if paginate:
        cursor_filtered = (
            [e for e in matched if e["id"] < before] if before is not None else matched
        )
        items = cursor_filtered[:limit]
        has_more = len(cursor_filtered) > limit
        next_before = items[-1]["id"] if has_more and items else None
    else:
        items = matched[:MAX_EXPORT_ROWS]
        has_more = len(matched) > MAX_EXPORT_ROWS
        next_before = None

    counts = {
        "all": sum(cat_counts.values()),
        **{c: cat_counts.get(c, 0) for c in CATEGORIES},
        "danger": danger_count,
        "warn": warn_count,
    }

    facets = {
        "roles": [
            {"value": r, "label": ROLE_LABELS[r], "count": role_counts[r]}
            for r in ROLE_ORDER
            if role_counts.get(r, 0) > 0
        ],
        "people": [
            {**people_meta[u_key], "count": cnt}
            for u_key, cnt in sorted(
                people_counts.items(),
                key=lambda kv: (-kv[1], people_meta[kv[0]]["display_name"].lower()),
            )
        ],
        "projects": [
            {"name": name, "count": cnt}
            for name, cnt in sorted(project_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
        ],
    }

    return {
        "items": items,
        "next_before": next_before,
        "has_more": has_more,
        "total_matched": total_matched,
        "counts": counts,
        "facets": facets,
    }


def render_csv(items: list[dict[str, Any]], tz_offset_min: int | None = None) -> str:
    """Serialize enriched activity entries to Excel-friendly, formula-safe RFC 4180 CSV.

    `tz_offset_min` matches JS `Date.prototype.getTimezoneOffset()` (e.g. -330 for IST +05:30).
    """
    local_tz = timezone(timedelta(minutes=-tz_offset_min)) if tz_offset_min is not None else UTC
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM so Excel displays names/symbols cleanly
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(
        [
            "ID",
            "Date",
            "Time",
            "Username",
            "Display Name",
            "Role",
            "Category",
            "Severity",
            "Action",
            "Detail",
            "Project",
            "IP",
            "Timestamp (UTC)",
        ]
    )
    for item in items:
        at_ms = item.get("at_ms") or 0
        dt_utc = datetime.fromtimestamp(at_ms / 1000, tz=UTC)
        dt_local = dt_utc.astimezone(local_tz)
        writer.writerow(
            [
                item.get("id", ""),
                dt_local.strftime("%Y-%m-%d"),
                dt_local.strftime("%I:%M:%S %p"),
                csv_safe(item.get("username", "")),
                csv_safe(item.get("display_name", "")),
                csv_safe(item.get("role_label", item.get("role", ""))),
                csv_safe(item.get("category", "")),
                csv_safe(item.get("severity", "")),
                csv_safe(item.get("action", "")),
                csv_safe(item.get("detail", "")),
                csv_safe(item.get("project", "")),
                csv_safe(item.get("ip", "")),
                dt_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
            ]
        )
    return buf.getvalue()


def audit_note(text: str) -> None:
    box = _note.get()
    if box is not None:
        box["text"] = text


async def record(
    db: AsyncSession, request: Request, username: str, action: str,
    detail: str = "", project: str = "", merge: bool = False,
) -> None:
    """Save one line. A failure is only logged: the work itself is already done.
    `merge`: the same thing again within 10 minutes (settings save as you go) is one line."""
    now_ms = int(time.time() * 1000)
    try:
        if merge:
            last = await db.scalar(
                select(AuditLog)
                .where(AuditLog.username == username[:64])
                .order_by(AuditLog.id.desc())
                .limit(1)
            )
            if (
                last is not None
                and now_ms - last.created_at_ms < 600_000
                and (last.action, last.detail, last.project)
                == (action[:120], detail[:300], project[:128])
            ):
                return
        db.add(
            AuditLog(
                created_at_ms=now_ms,
                username=username[:64],
                action=action[:120],
                detail=detail[:300],
                project=project[:128],
                ip=client_ip(request)[:64],
            )
        )
        await db.commit()
    except Exception:
        await db.rollback()
        logger.exception("Saving the activity %r failed", action)


def audited(action: str, merge: bool = False) -> Callable[..., AsyncGenerator[None, None]]:
    async def _record(
        request: Request,
        db: AsyncSession = Depends(get_db),
        user: dict[str, Any] = Depends(get_current_user),
    ) -> AsyncGenerator[None, None]:
        box = {"text": ""}
        _note.set(box)
        raw = request.path_params.get("project_id") or request.headers.get("x-project-id") or ""
        project = ""
        if str(raw).isdigit() and not request.url.path.startswith("/api/team"):
            project = await db.scalar(select(Project.name).where(Project.id == int(raw))) or ""
        yield  # an error in the route ends it here: nothing is saved
        await record(db, request, str(user["sub"]), action, box["text"], project, merge)

    return _record


async def prune(db: AsyncSession, now_ms: int) -> None:
    await db.execute(delete(AuditLog).where(AuditLog.created_at_ms < now_ms - KEEP_MS))
    await db.commit()
