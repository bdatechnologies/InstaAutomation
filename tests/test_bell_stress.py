"""The bell under pressure: nothing lost at the moment of a click, right names, nothing leaked."""

import time

import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.notification import Notification
from app.models.project import Project
from app.services import notifications as svc
from app.services.chatbot_rules import apply_chatbot_rules
from app.services.notifications import add_notifications, contact_name
from tests.test_chat_access import _admin, _login, _setup


async def _bell(client: AsyncClient, query: str = "") -> dict[str, tuple[str, bool]]:
    items = (await client.get(f"/api/notifications{query}")).json()["items"]
    return {i["subscriber_id"]: (i["kind"], i["is_read"]) for i in items}


async def _entry(db: AsyncSession, project: Project, sid: str, at: int, **more: object) -> None:
    row = {"username": "ravi", "kind": "message", "title": "t", "body": "b", **more}
    db.add(Notification(project_id=project.id, subscriber_id=sid, created_at_ms=at, **row))
    await db.commit()


@pytest.mark.parametrize("action", ["clear", "read"])
async def test_a_message_that_came_in_just_before_the_click_stays(
    api_client: AsyncClient, db_session: AsyncSession, action: str
) -> None:
    project, _ = await _setup(api_client, db_session)
    await _login(api_client, "ravi")
    now = int(time.time() * 1000)
    await _entry(db_session, project, "web:none", now - 1000)
    await _entry(db_session, project, "web:billing", now)  # not on the screen yet
    query = f"?until={now - 1000}"
    if action == "clear":
        await api_client.delete(f"/api/notifications{query}")
        assert await _bell(api_client) == {"web:billing": ("message", False)}
        await api_client.delete("/api/notifications")  # an older open page clears it all
        assert await _bell(api_client) == {}
    else:
        await api_client.post(f"/api/notifications/read-all{query}")
        seen = await _bell(api_client)
        assert seen["web:none"][1] is True and seen["web:billing"][1] is False


async def test_overdue_alerts_follow_the_chat(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _ = await _setup(api_client, db_session)
    now = int(time.time() * 1000)
    for sid in ("web:mine", "web:delivery"):
        await _entry(db_session, project, sid, now, username="tara", kind="overdue")
    await _login(api_client, "tara")
    assert set(await _bell(api_client)) == {"web:mine"}


async def test_many_messages_keep_one_entry_each_and_ask_once(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _ = await _setup(api_client, db_session)
    people = ["admin", "ravi"]
    for text in ("one", "two", "three"):
        await add_notifications(db_session, project.id, people, "message", "web:none", "New", text)
        await db_session.commit()
    rows = (await db_session.scalars(select(Notification))).all()
    assert sorted((n.username, n.body) for n in rows) == [("admin", "three"), ("ravi", "three")]

    asked: list[str] = []
    engine = db_session.get_bind()

    def note(_c: object, _cur: object, sql: str, *_: object) -> None:
        if sql.startswith("SELECT") and "FROM notifications" in sql:
            asked.append(sql)

    event.listen(engine, "before_cursor_execute", note)
    try:
        await add_notifications(db_session, project.id, people, "message", "web:none", "New", "4")
        await db_session.commit()
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert len(asked) == 1  # not one per teammate

    # Read: the next message is news again, as an entry of its own.
    await _admin(api_client)
    await api_client.post("/api/notifications/read-all")
    await add_notifications(db_session, project.id, ["admin"], "message", "web:none", "New", "5")
    await db_session.commit()
    mine = select(func.count()).select_from(Notification).where(Notification.username == "admin")
    assert await db_session.scalar(mine) == 2


@pytest.mark.parametrize(
    ("channel", "name"),
    [("web", "Website visitor"), ("whatsapp", "WhatsApp user"), ("telegram", "Telegram user"),
     ("email", "Email contact"), ("instagram", "Instagram user")],
)
def test_someone_without_a_name_is_called_by_their_app(channel: str, name: str) -> None:
    assert contact_name(Lead(subscriber_id="x", channel=channel)) == name
    assert contact_name(Lead(subscriber_id="x", channel=channel, first_name="Asha")) == "Asha"


async def test_a_message_for_a_deleted_chat_leaves_no_entry(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = await _setup(api_client, db_session)

    class _Same:
        async def __aenter__(self) -> AsyncSession:
            return db_session

        async def __aexit__(self, *_: object) -> None:
            return None

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(svc, "AsyncSessionLocal", _Same)
    await svc.notify_new_message(project.id, "web:gone", "hello")
    assert await db_session.scalar(select(func.count()).select_from(Notification)) == 0
    await svc.notify_new_message(project.id, "web:none", "hello")
    assert (await db_session.scalar(select(func.count()).select_from(Notification)) or 0) >= 2


async def test_a_rule_that_assigns_a_chat_tells_that_person(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, _ = await _setup(api_client, db_session)
    rule = {
        "id": "r1", "name": "Refunds", "enabled": True, "trigger": "message_contains",
        "keywords": "refund", "match_mode": "any", "assign_to": "ravi",
    }
    project.widget_settings = {"chatbot_rules": [rule]}
    await db_session.commit()
    now = int(time.time() * 1000)
    for sid in ("web:none", "web:mine"):  # the second already has someone: nothing to tell
        lead = await db_session.scalar(select(Lead).where(Lead.subscriber_id == sid))
        assert lead is not None
        await apply_chatbot_rules(
            db_session, project, lead, trigger="message_contains", text="refund", now_ms=now
        )
    rows = (await db_session.scalars(select(Notification))).all()
    assert [(n.username, n.subscriber_id, n.title) for n in rows] == [
        ("ravi", "web:none", "Rule “Refunds” assigned you a chat")
    ]
