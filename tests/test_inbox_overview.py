"""The dashboard's chats and counts: the same as the Inbox list says, without loading it all."""

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from tests.test_chat_access import _login, _setup


async def _add(db: AsyncSession, project: Project) -> None:
    rows = [
        ("open1", "open", "active", True, {}),
        ("open2", "open", "active", True, {"assigned_to": "ravi"}),
        ("open3", "open", "active", False, {"assigned_to": None}),
        ("open4", "open", "active", False, {"assigned_to": ""}),
        ("closed", "closed", "active", True, {}),
        ("snoozed", "snoozed", "active", True, {}),
        ("blocked", "open", "blocked", True, {}),
    ]
    for i, (name, state, status, human, meta) in enumerate(rows):
        db.add(Lead(project_id=project.id, subscriber_id=f"web:{name}", channel="web",
                    first_name=name, conversation_status=state, status=status, needs_human=human,
                    metadata_json=meta, last_inbound_at=5000 + i))
        db.add(Message(project_id=project.id, subscriber_id=f"web:{name}", role="lead",
                       text=f"hello from {name}", created_at_ms=5000 + i))
    other = Project(name="Other")
    db.add(other)
    await db.flush()
    db.add(Lead(project_id=other.id, subscriber_id="web:elsewhere", channel="web",
                needs_human=True, last_inbound_at=9999))
    await db.commit()


async def test_overview_agrees_with_the_inbox_list(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _ = await _setup(api_client, db_session)
    await _add(db_session, project)
    for who in ("admin", "ravi", "tara"):
        if who != "admin":
            await _login(api_client, who)
        full = (await api_client.get("/api/inbox/threads")).json()
        still_open = [
            t for t in full if t["status"] != "blocked" and t["conversation_status"] == "open"
        ]
        seen = (await api_client.get("/api/inbox/overview")).json()
        assert [t["subscriber_id"] for t in seen["threads"]] == [
            t["subscriber_id"] for t in still_open[:5]
        ]
        assert seen["needs_reply"] == sum(t["needs_human"] for t in still_open)
        assert seen["unassigned"] == sum(not t["assigned_to"] for t in still_open)
        assert seen["threads"][0]["last_message"]
    # Tara, limited to her teams' chats, never sees the others here either.
    assert {t["subscriber_id"] for t in seen["threads"]} == {"web:billing", "web:mine"}


async def test_overview_of_an_empty_project_and_signed_out(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _setup(api_client, db_session)
    empty = Project(name="Empty")
    db_session.add(empty)
    await db_session.commit()
    got = await api_client.get("/api/inbox/overview", headers={"X-Project-Id": str(empty.id)})
    assert got.json() == {"threads": [], "needs_reply": 0, "unassigned": 0}
    await api_client.post("/api/auth/logout")
    assert (await api_client.get("/api/inbox/overview")).status_code == 401
