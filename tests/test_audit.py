"""Tests for the upgraded Admin Activity Log API and service helpers."""

import csv
import io
import time
from collections.abc import AsyncGenerator

import pytest
from fastapi import FastAPI, HTTPException, status
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.deps import get_main_admin
from app.api.routes.audit import router as audit_router
from app.core.config import get_settings
from app.core.database import Base, get_db
from app.models.audit import AuditLog
from app.models.project import Project
from app.models.team import ProjectMember, TeamUser
from app.services import audit
from app.services.chat_access import SCOPE_ALL, SCOPE_MANAGER


@pytest.fixture
async def db_and_app() -> AsyncGenerator[tuple[AsyncSession, FastAPI, dict[str, object]], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    app = FastAPI()
    app.include_router(audit_router)

    auth_state: dict[str, object] = {"user": {"sub": get_settings().ADMIN_USERNAME, "role": "admin", "uid": None}}

    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as s:
            yield s

    async def override_main_admin() -> dict[str, object]:
        u = auth_state["user"]
        if u is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Auth required")
        assert isinstance(u, dict)
        if u.get("role") != "admin" or u.get("uid") is not None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Main admin only")
        return u

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_main_admin] = override_main_admin

    async with session_factory() as session:
        yield session, app, auth_state

    await engine.dispose()


async def _seed(db: AsyncSession) -> dict[str, int]:
    now_ms = int(time.time() * 1000)
    day_ms = 24 * 60 * 60 * 1000

    p1 = Project(name="Acme")
    p2 = Project(name="Beta")
    db.add_all([p1, p2])
    await db.flush()

    extra_admin = TeamUser(
        username="alex", display_name="Alex Admin", password_hash="x", is_admin=True, is_active=True
    )
    pm_user = TeamUser(
        username="priya", display_name="Priya Manager", password_hash="x", is_admin=False, is_active=True
    )
    agent_user = TeamUser(
        username="sam", display_name="Sam Agent", password_hash="x", is_admin=False, is_active=True
    )
    db.add_all([extra_admin, pm_user, agent_user])
    await db.flush()

    db.add_all(
        [
            ProjectMember(user_id=pm_user.id, project_id=p1.id, scope=SCOPE_MANAGER),
            ProjectMember(user_id=agent_user.id, project_id=p2.id, scope=SCOPE_ALL),
        ]
    )

    admin_name = get_settings().ADMIN_USERNAME
    entries = [
        AuditLog(
            created_at_ms=now_ms - 40 * day_ms,
            username="ghost",
            action="Signed in",
            detail="old login",
            project="",
            ip="10.0.0.1",
        ),
        AuditLog(
            created_at_ms=now_ms - 5 * day_ms,
            username="Meta",
            action="Deleted a person's Instagram data",
            detail="Request R-101",
            project="",
            ip="10.0.0.2",
        ),
        AuditLog(
            created_at_ms=now_ms - 3 * day_ms,
            username="sam",
            action="Downloaded contacts",
            detail="=HYPERLINK(\"http://evil\")",
            project="Beta",
            ip="10.0.0.3",
        ),
        AuditLog(
            created_at_ms=now_ms - 2 * day_ms,
            username="priya",
            action="Changed project settings",
            detail="Updated greeting",
            project="Acme",
            ip="10.0.0.4",
        ),
        AuditLog(
            created_at_ms=now_ms - 1 * day_ms,
            username="alex",
            action="Added a teammate",
            detail="@NewUser",
            project="Acme",
            ip="10.0.0.5",
        ),
        AuditLog(
            created_at_ms=now_ms - 1000,
            username=admin_name,
            action="Deleted a project",
            detail="-OldProject",
            project="Old",
            ip="127.0.0.1",
        ),
    ]
    db.add_all(entries)
    await db.commit()
    return {"now_ms": now_ms, "day_ms": day_ms, "newest_id": entries[-1].id}


def test_classify_action_and_csv_safe() -> None:
    assert audit.classify_action("Changed project settings") == ("changes", "info")
    assert audit.classify_action("Deleted a project") == ("deletes", "danger")
    assert audit.classify_action("Disconnected Instagram") == ("deletes", "warn")
    assert audit.classify_action("Added a teammate") == ("team", "info")
    assert audit.classify_action("Removed a teammate") == ("team", "danger")
    assert audit.classify_action("Downloaded chats") == ("exports", "info")
    assert audit.classify_action("Locked for 15 minutes") == ("signins", "danger")
    assert audit.classify_action("Used a backup code") == ("signins", "warn")
    assert audit.classify_action("Something unexpected") == ("other", "info")

    for bad in ("=SUM(A1)", "+cmd", "-1", "@foo", "\ttab", "\rcr"):
        assert audit.csv_safe(bad).startswith("'")
    assert audit.csv_safe("Normal text") == "Normal text"


@pytest.mark.anyio
async def test_access_control_and_legacy_endpoint(db_and_app: tuple[AsyncSession, FastAPI, dict[str, object]]) -> None:
    db, app, auth_state = db_and_app
    await _seed(db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        auth_state["user"] = None
        assert (await client.get("/api/audit")).status_code == 401
        assert (await client.get("/api/audit/feed")).status_code == 401
        assert (await client.get("/api/audit/export")).status_code == 401

        auth_state["user"] = {"sub": "sam", "role": "agent", "uid": 3}
        assert (await client.get("/api/audit")).status_code == 403
        assert (await client.get("/api/audit/feed")).status_code == 403
        assert (await client.get("/api/audit/export")).status_code == 403

        auth_state["user"] = {"sub": "alex", "role": "admin", "uid": 1}
        assert (await client.get("/api/audit")).status_code == 403
        assert (await client.get("/api/audit/feed")).status_code == 403
        assert (await client.get("/api/audit/export")).status_code == 403

        auth_state["user"] = {"sub": get_settings().ADMIN_USERNAME, "role": "admin", "uid": None}
        r = await client.get("/api/audit")
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) == 6
        assert rows[0]["role"] == "main_admin"
        assert rows[0]["category"] == "deletes"
        assert rows[0]["severity"] == "danger"
        assert rows[0]["display_name"] == get_settings().ADMIN_USERNAME

        older = (await client.get("/api/audit", params={"before": rows[0]["id"], "limit": 2})).json()
        assert len(older) == 2
        assert older[0]["role"] == "admin"
        assert older[1]["role"] == "pm"
        assert older[1]["display_name"] == "Priya Manager"


@pytest.mark.anyio
async def test_feed_filters_counts_facets_and_pagination(
    db_and_app: tuple[AsyncSession, FastAPI, dict[str, object]],
) -> None:
    db, app, _auth_state = db_and_app
    meta = await _seed(db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Unfiltered with pagination
        page1 = (await client.get("/api/audit/feed", params={"limit": 2})).json()
        assert page1["total_matched"] == 6
        assert len(page1["items"]) == 2
        assert page1["has_more"] is True
        assert page1["next_before"] == page1["items"][-1]["id"]
        assert page1["counts"] == {
            "all": 6,
            "changes": 1,
            "deletes": 2,
            "team": 1,
            "exports": 1,
            "signins": 1,
            "other": 0,
            "danger": 2,
            "warn": 0,
        }
        roles_map = {r["value"]: r["count"] for r in page1["facets"]["roles"]}
        assert roles_map == {
            "main_admin": 1,
            "admin": 1,
            "pm": 1,
            "agent": 1,
            "system": 1,
            "unknown": 1,
        }
        assert {p["name"]: p["count"] for p in page1["facets"]["projects"]} == {
            "Acme": 2,
            "Beta": 1,
            "Old": 1,
        }

        page2 = (
            await client.get("/api/audit/feed", params={"before": page1["next_before"], "limit": 10})
        ).json()
        assert len(page2["items"]) == 4
        assert page2["has_more"] is False
        assert page2["next_before"] is None

        # Category filter keeps pre-category counts accurate
        cat = (await client.get("/api/audit/feed", params={"category": "exports"})).json()
        assert cat["total_matched"] == 1
        assert cat["items"][0]["username"] == "sam"
        assert cat["counts"]["all"] == 6
        assert cat["counts"]["exports"] == 1

        # Role filter
        pm = (await client.get("/api/audit/feed", params={"role": "pm"})).json()
        assert pm["total_matched"] == 1
        assert pm["items"][0]["username"] == "priya"

        unknown = (await client.get("/api/audit/feed", params={"role": "unknown"})).json()
        assert unknown["total_matched"] == 1
        assert unknown["items"][0]["role_label"] == "Former user"

        # Username & project filters
        by_user = (await client.get("/api/audit/feed", params={"username": "META"})).json()
        assert by_user["total_matched"] == 1
        assert by_user["items"][0]["role"] == "system"

        by_proj = (await client.get("/api/audit/feed", params={"project": "Acme"})).json()
        assert by_proj["total_matched"] == 2

        # Search by display_name
        by_q = (await client.get("/api/audit/feed", params={"q": "Priya Manager"})).json()
        assert by_q["total_matched"] == 1
        assert by_q["items"][0]["username"] == "priya"

        # Days filter excludes 40-day-old row
        recent = (await client.get("/api/audit/feed", params={"days": 30})).json()
        assert recent["total_matched"] == 5
        # Facets still include 180-day history (including ghost)
        assert any(p["username"] == "ghost" for p in recent["facets"]["people"])

        # Explicit from_ms / to_ms overrides days
        window = (
            await client.get(
                "/api/audit/feed",
                params={
                    "days": 1,
                    "from_ms": meta["now_ms"] - 4 * meta["day_ms"],
                    "to_ms": meta["now_ms"] - 2 * meta["day_ms"] + 1000,
                },
            )
        ).json()
        assert {i["username"] for i in window["items"]} == {"sam", "priya"}


@pytest.mark.anyio
async def test_csv_export_formula_safe_and_filtered(
    db_and_app: tuple[AsyncSession, FastAPI, dict[str, object]],
) -> None:
    db, app, _auth_state = db_and_app
    await _seed(db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/api/audit/export", params={"tz_offset_min": -330})
        assert r.status_code == 200
        assert "text/csv" in r.headers["content-type"]
        assert "activity-log.csv" in r.headers["content-disposition"]
        assert r.text.startswith("\ufeff")

        parsed = list(csv.reader(io.StringIO(r.text.lstrip("\ufeff"))))
        assert parsed[0] == [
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
        assert len(parsed) == 7  # header + 6 rows
        assert parsed[1][12].endswith(" UTC")
        assert "E+" not in parsed[1][1] and "E+" not in parsed[1][2]

        details = [row[9] for row in parsed[1:]]
        assert any(d.startswith("'=HYPERLINK") for d in details)
        assert any(d == "'@NewUser" for d in details)
        assert any(d == "'-OldProject" for d in details)

        filtered = await client.get("/api/audit/export", params={"role": "agent"})
        f_rows = list(csv.reader(io.StringIO(filtered.text.lstrip("\ufeff"))))
        assert len(f_rows) == 2
        assert f_rows[1][3] == "sam"
