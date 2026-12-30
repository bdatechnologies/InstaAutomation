"""Inbox chat themes are saved per person and per project, and never leak to either."""

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.project import Project
from app.models.setting import AppSetting
from app.models.team import ProjectMember, TeamUser

TINY_JPEG = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2w=="


URL = "/api/auth/me/chat-theme"


async def _login(client: AsyncClient, username: str, password: str) -> None:
    res = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text


async def _teammate(db: AsyncSession, project: Project) -> None:
    user = TeamUser(
        username="udayan",
        display_name="Udayan",
        password_hash=hash_password("agent-pass-123"),
        is_active=True,
    )
    db.add(user)
    await db.flush()
    db.add(ProjectMember(user_id=user.id, project_id=project.id))
    await db.commit()


async def test_chat_theme_is_saved_per_person(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    api_client.headers["X-Project-Id"] = str(project.id)
    await _teammate(db_session, project)
    s = get_settings()

    await _login(api_client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD)
    assert (await api_client.get("/api/auth/me/chat-theme")).json() == {
        "theme": "default",
        "dim": 0.0,
        "image": None,
        "chats": {},
    }
    res = await api_client.put(
        "/api/auth/me/chat-theme", json={"theme": "doodle-green", "dim": 0.2}
    )
    assert res.status_code == 200, res.text
    assert (await api_client.get("/api/auth/me/chat-theme")).json() == {
        "theme": "doodle-green",
        "dim": 0.2,
        "image": None,
        "chats": {},
    }
    res = await api_client.put(
        "/api/auth/me/chat-theme", json={"theme": "custom", "dim": 0.4, "image": TINY_JPEG}
    )
    assert res.status_code == 200
    assert (await api_client.get("/api/auth/me/chat-theme")).json()["image"] == TINY_JPEG

    # A teammate on the same browser has their own theme.
    await api_client.post("/api/auth/logout")
    await _login(api_client, "udayan", "agent-pass-123")
    assert (await api_client.get("/api/auth/me/chat-theme")).json()["theme"] == "default"

    await api_client.post("/api/auth/logout")
    await _login(api_client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD)
    assert (await api_client.get("/api/auth/me/chat-theme")).json()["theme"] == "custom"


async def test_chat_theme_rejects_bad_input(api_client: AsyncClient, project: Project) -> None:
    api_client.headers["X-Project-Id"] = str(project.id)
    s = get_settings()
    await _login(api_client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD)
    bad = [
        {"theme": "Bad Theme!"},
        {"theme": "plain-navy", "dim": 0.95},
        {"theme": "custom", "image": "javascript:alert(1)"},
        {"theme": "custom", "image": "data:image/svg+xml;base64,PHN2Zz4="},
    ]
    for body in bad:
        res = await api_client.put("/api/auth/me/chat-theme", json=body)
        assert res.status_code in (400, 422), (body, res.status_code)


async def test_chat_theme_needs_sign_in(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/auth/me/chat-theme")).status_code == 401
    assert (
        await api_client.put("/api/auth/me/chat-theme", json={"theme": "default"})
    ).status_code == 401


async def test_chat_theme_per_chat(api_client: AsyncClient, project: Project) -> None:
    """A theme can be saved for single chats on top of the all-chats theme."""
    client = api_client
    client.headers["X-Project-Id"] = str(project.id)
    s = get_settings()
    await _login(client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD)
    body = {
        "theme": "doodle-blue",
        "dim": 0.1,
        "image": None,
        "chats": {
            "web:demo-1": {"theme": "grad-sunset", "dim": 0.3},
            "1789": {"theme": "default", "dim": 0},
        },
    }
    r = await client.put("/api/auth/me/chat-theme", json=body)
    assert r.status_code == 200
    got = (await client.get("/api/auth/me/chat-theme")).json()
    assert got["theme"] == "doodle-blue"
    assert got["chats"]["web:demo-1"] == {"theme": "grad-sunset", "dim": 0.3}
    assert got["chats"]["1789"]["theme"] == "default"

    bad = {**body, "chats": {"web:demo-1": {"theme": "<script>", "dim": 0}}}
    assert (await client.put("/api/auth/me/chat-theme", json=bad)).status_code == 400
    too_dim = {**body, "chats": {"web:demo-1": {"theme": "plain-plum", "dim": 0.99}}}
    assert (await client.put("/api/auth/me/chat-theme", json=too_dim)).status_code == 422


async def test_each_project_has_its_own_theme(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    other = Project(name="AdsAssist")
    db_session.add(other)
    await db_session.commit()
    mine, theirs = ({"X-Project-Id": str(p.id)} for p in (project, other))
    s = get_settings()
    await _login(api_client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD)

    look = {"theme": "doodle-blue", "chats": {"web:1": {"theme": "plain-navy", "dim": 0}}}
    assert (await api_client.put(URL, json=look, headers=mine)).status_code == 200
    assert (await api_client.get(URL, headers=theirs)).json()["theme"] == "default"
    await api_client.put(URL, json={"theme": "doodle-green"}, headers=theirs)
    kept = (await api_client.get(URL, headers=mine)).json()
    assert kept["theme"] == "doodle-blue" and list(kept["chats"]) == ["web:1"]
    assert (await api_client.get(URL)).status_code == 400  # which project?

    # Deleting a project takes its themes along, and only its own.
    assert (await api_client.delete(f"/api/projects/{other.id}")).status_code == 204
    keys = list(await db_session.scalars(select(AppSetting.key)))
    left = [k for k in keys if k.startswith("chat_theme")]
    assert left == [f"chat_theme_in:{project.id}:{s.ADMIN_USERNAME}"]


async def test_a_teammate_has_no_theme_in_a_project_they_are_not_in(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    other = Project(name="AdsAssist")
    db_session.add(other)
    await db_session.commit()
    await _teammate(db_session, project)
    await _login(api_client, "udayan", "agent-pass-123")
    for p, code in ((project, 200), (other, 403)):
        head = {"X-Project-Id": str(p.id)}
        r = await api_client.put(URL, json={"theme": "doodle-blue"}, headers=head)
        assert r.status_code == code
