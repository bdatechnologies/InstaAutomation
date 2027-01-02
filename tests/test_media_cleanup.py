"""Deleting a chat removes its own files from Cloudinary, never shared ones."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis.aioredis
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.banner import WebsiteBanner
from app.models.flow import Flow
from app.models.help import HelpArticle, HelpArticleVersion
from app.models.knowledge import BotReplyLog, KnowledgeItem
from app.models.lead import Lead
from app.models.message import MediaCache, Message
from app.models.notification import Notification
from app.models.project import Project
from app.models.saved_reply import SavedReply
from app.models.setting import AppSetting
from app.models.update import ProjectUpdate
from app.services.bot.health import prune as prune_bot_replies
from app.services.conversations import delete_conversation
from app.services.media import cleanup
from app.services.notifications import DAY_MS
from app.services.notifications import prune as prune_notifications

CLOUD = "demo-cloud"
BASE = f"https://res.cloudinary.com/{CLOUD}"
PHOTO = f"{BASE}/image/upload/v1/instaflow/assets/photo1.jpg"
PDF = f"{BASE}/raw/upload/v1/instaflow/assets/price-list-ab12.pdf"
SHARED = f"{BASE}/image/upload/v1/instaflow/assets/promo.png"
IG_COPY = f"{BASE}/image/upload/v1/instaflow/inbox/igmedia.jpg"


@pytest.fixture(autouse=True)
def cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "CLOUDINARY_CLOUD_NAME", CLOUD)


def test_only_our_own_files_are_recognised() -> None:
    assert cleanup.asset_of(PHOTO) == ("image", "instaflow/assets/photo1")
    assert cleanup.asset_of(PDF) == ("raw", "instaflow/assets/price-list-ab12.pdf")
    assert (
        cleanup.asset_of("https://res.cloudinary.com/someone-else/image/upload/v1/instaflow/a.jpg")
        is None
    )
    assert cleanup.asset_of(f"{BASE}/image/upload/v1/marketing/banner.jpg") is None
    assert cleanup.asset_of("https://example.com/a.jpg") is None


async def _chat(db: AsyncSession, project: Project, sid: str, urls: list[str], mid: str) -> None:
    db.add(Lead(project_id=project.id, subscriber_id=sid, channel="web"))
    await db.flush()
    db.add(
        Message(
            project_id=project.id,
            subscriber_id=sid,
            role="agent",
            text="",
            mid=mid,
            attachments=[{"type": "image", "url": u} for u in urls],
            created_at_ms=1,
        )
    )


async def test_delete_chat_files_but_keep_shared_ones(
    db_session: AsyncSession, fake_redis: fakeredis.aioredis.FakeRedis
) -> None:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.flush()
    await _chat(db_session, project, "web:1", [PHOTO, PDF, SHARED], "m1")
    await _chat(db_session, project, "web:2", [SHARED], "m2")  # the same file in another chat
    db_session.add(MediaCache(mid="m1", cloudinary_url=IG_COPY, media_type="image"))
    db_session.add(
        Flow(
            project_id=project.id,
            name="Promo",
            trigger_type="comment",
            status="draft",
            enabled=True,
            draft_graph={"nodes": [{"data": {"attachment_url": PHOTO.replace("photo1", "flow")}}]},
            published_graph={},
        )
    )
    await db_session.commit()

    urls = await delete_conversation(db_session, project.id, "web:1")
    assert set(urls) == {PHOTO, PDF, SHARED, IG_COPY}
    assert await db_session.scalar(select(MediaCache).where(MediaCache.mid == "m1")) is None

    deleted: list[tuple[list[str], str]] = []

    def fake_delete(ids: list[str], resource_type: str, **_: Any) -> dict[str, Any]:
        deleted.append((sorted(ids), resource_type))
        return {}

    with (
        patch("app.services.media.cloudinary_svc.configure_cloudinary", return_value=True),
        patch("cloudinary.api.delete_resources", side_effect=fake_delete),
    ):
        count = await cleanup.delete_unused_media(db_session, urls)

    assert count == 3
    assert sorted(deleted) == [
        (["instaflow/assets/photo1", "instaflow/inbox/igmedia"], "image"),
        (["instaflow/assets/price-list-ab12.pdf"], "raw"),
    ]  # the promo image is still used in chat 2, so it stays


async def test_files_used_by_an_automation_are_kept(
    db_session: AsyncSession, fake_redis: fakeredis.aioredis.FakeRedis
) -> None:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.flush()
    db_session.add(
        Flow(
            project_id=project.id,
            name="Promo",
            trigger_type="comment",
            status="published",
            enabled=True,
            draft_graph={},
            published_graph={"nodes": [{"data": {"attachment_url": SHARED}}]},
        )
    )
    await db_session.commit()
    with (
        patch("app.services.media.cloudinary_svc.configure_cloudinary", return_value=True),
        patch("cloudinary.api.delete_resources") as delete_resources,
    ):
        assert await cleanup.delete_unused_media(db_session, [SHARED]) == 0
        delete_resources.assert_not_called()


async def test_inbox_delete_schedules_the_cleanup(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.flush()
    await _chat(db_session, project, "web:9", [PDF], "m9")
    await db_session.commit()
    pool = MagicMock()
    pool.enqueue_job = AsyncMock()
    transport: Any = api_client._transport
    transport.app.state.arq = pool

    s = get_settings()
    await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    api_client.headers["X-Project-Id"] = str(project.id)
    res = await api_client.delete("/api/inbox/threads/web:9")
    assert res.status_code == 204
    pool.enqueue_job.assert_awaited_once_with("delete_media_job", [PDF])


async def _count(db: AsyncSession, model: Any, sid: str) -> int:
    rows = await db.scalars(select(model).where(model.subscriber_id == sid))
    return len(rows.all())


async def test_a_deleted_person_is_in_no_table_but_nothing_breaks(
    db_session: AsyncSession, fake_redis: fakeredis.aioredis.FakeRedis
) -> None:
    from app.models.comment import CommentEvent
    from app.models.flow import FlowSend
    from app.models.link import LinkClick, TrackedLink

    project, other_project = Project(name="Shop"), Project(name="Other")
    db_session.add_all([project, other_project])
    await db_session.flush()
    for p in (project, other_project):  # the same person writes to two brands
        db_session.add(Lead(project_id=p.id, subscriber_id="ig1", channel="instagram"))
        flow = Flow(
            project_id=p.id, name="F", trigger_type="comment", status="draft", enabled=True,
            draft_graph={}, published_graph={},
        )
        db_session.add(flow)
        await db_session.flush()
        k = f"p{p.id}"
        db_session.add_all([
            Notification(username="admin", project_id=p.id, kind="message", subscriber_id="ig1",
                         title="New message", body="my secret", created_at_ms=1),
            TrackedLink(code=k, project_id=p.id, subscriber_id="ig1", target_url="https://a.b",
                        created_at_ms=1),
            LinkClick(code=k, subscriber_id="ig1", user_agent="iPhone", created_at_ms=1),
            CommentEvent(project_id=p.id, comment_id="c1", subscriber_id="ig1", username="ravi",
                         text="price?", status="sent", created_at_ms=1),
            CommentEvent(project_id=p.id, comment_id="c2", subscriber_id="ig1", username="ravi",
                         text="hello?", status="queued", created_at_ms=2),
            BotReplyLog(project_id=p.id, kind="answer", source="qa", channel="instagram",
                        subscriber_id="ig1", created_at_ms=1),
            FlowSend(flow_id=flow.id, node_id="n", subscriber_id="ig1", mid=f"m{k}", status="sent",
                     created_at_ms=1),
        ])
    await db_session.commit()
    mine, others = project.id, other_project.id
    await delete_conversation(db_session, mine, "ig1")
    db_session.expire_all()

    # The other brand keeps its own chat and records.
    for model, left in ((Notification, 1), (TrackedLink, 1), (LinkClick, 1), (CommentEvent, 2),
                        (BotReplyLog, 1), (FlowSend, 1), (Lead, 1)):
        assert await _count(db_session, model, "ig1") == left, model
    # The short link still opens, the comments stay known (or the bot would answer them again).
    link = await db_session.get(TrackedLink, f"p{mine}")
    assert link is not None and link.target_url == "https://a.b"
    comments = (
        await db_session.scalars(
            select(CommentEvent).where(CommentEvent.project_id == mine)
            .order_by(CommentEvent.comment_id)
        )
    ).all()
    assert [(c.comment_id, c.text, c.username, c.status) for c in comments] == [
        ("c1", "", None, "sent"), ("c2", "", None, "ignored"),
    ]
    kept = await db_session.scalars(
        select(CommentEvent.status).where(CommentEvent.project_id == others)
    )
    assert sorted(kept.all()) == ["queued", "sent"]


async def test_deleting_a_merged_chat(
    db_session: AsyncSession, fake_redis: fakeredis.aioredis.FakeRedis
) -> None:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.flush()
    pid = project.id

    async def merged_pair() -> None:
        await _chat(db_session, project, "web:main", [PHOTO], "m1")
        await _chat(db_session, project, "web:old", [PDF], "m2")
        main = await db_session.get(Lead, (pid, "web:main"))
        old = await db_session.get(Lead, (pid, "web:old"))
        assert main is not None and old is not None
        main.metadata_json = {"merged_from": ["web:old"]}
        old.metadata_json = {"merged_into": "web:main"}
        await db_session.commit()

    # The team deletes what they see as one chat: both halves go, with their files.
    await merged_pair()
    urls = await delete_conversation(db_session, pid, "web:main", with_merged=True)
    assert set(urls) == {PHOTO, PDF}
    assert await _count(db_session, Lead, "web:old") == 0
    assert await _count(db_session, Message, "web:old") == 0

    # A visitor deletes only their own; the other one is an ordinary chat again.
    await merged_pair()
    assert await delete_conversation(db_session, pid, "web:main") == [PHOTO]
    db_session.expire_all()
    await db_session.refresh(project)
    old = await db_session.get(Lead, (pid, "web:old"))
    assert old is not None and old.metadata_json == {}
    await delete_conversation(db_session, pid, "web:old")

    await merged_pair()
    assert await delete_conversation(db_session, pid, "web:old", with_merged=True) == [PDF]
    db_session.expire_all()
    await db_session.refresh(project)
    main = await db_session.get(Lead, (pid, "web:main"))
    assert main is not None and main.metadata_json == {"merged_from": []}


def _pic(name: str) -> str:
    return f"{BASE}/image/upload/v1/instaflow/assets/{name}.png"


async def _signed_in(client: AsyncClient, db: AsyncSession) -> tuple[Project, AsyncMock]:
    project = Project(name="Shop")
    db.add(project)
    await db.commit()
    pool = MagicMock()
    pool.enqueue_job = AsyncMock()
    transport: Any = client._transport
    transport.app.state.arq = pool
    s = get_settings()
    await client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    client.headers["X-Project-Id"] = str(project.id)
    return project, pool.enqueue_job


async def test_pictures_go_with_what_they_were_in(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    project, queued = await _signed_in(api_client, db_session)
    cover, inside, other = _pic("cover"), _pic("inside"), _pic("other")
    body = {"title": "News", "image_url": cover, "body_html": f'<p>Hi</p><img src="{inside}">'}
    post = (await api_client.post("/api/updates", json=body)).json()
    queued.assert_not_awaited()
    # Taken out of an update that stays: a day later, so Undo still works. The rest isn't touched.
    path = f"/api/updates/{post['id']}"
    assert (await api_client.patch(path, json={"title": "Same pictures"})).status_code == 200
    queued.assert_not_awaited()
    assert (await api_client.patch(path, json={"image_url": other})).status_code == 200
    queued.assert_awaited_once_with("delete_media_job", [cover], _defer_by=timedelta(days=1))
    queued.reset_mock()
    assert (await api_client.delete(path)).status_code == 204
    queued.assert_awaited_once_with("delete_media_job", [inside, other])
    queued.reset_mock()

    flow = Flow(
        project_id=project.id, name="Promo", trigger_type="comment", status="draft", enabled=True,
        draft_graph={"nodes": [{"data": {"attachment_url": cover}}]}, published_graph={},
    )
    article = HelpArticle(
        project_id=project.id, title="A", slug="a", description="",
        body_html=f'<img src="{inside}">', created_at_ms=1, updated_at_ms=1,
    )
    db_session.add_all([flow, article])
    await db_session.flush()
    db_session.add(
        HelpArticleVersion(
            article_id=article.id, title="A", body_html=f'<img src="{cover}">', created_at_ms=1
        )
    )
    db_session.add(ProjectUpdate(project_id=project.id, title="b", image_url=other,
                                 created_at_ms=1, updated_at_ms=1))
    await db_session.commit()
    # A deleted project takes the pictures of its updates along too.
    assert {inside, cover, other} <= set(await cleanup.project_media(db_session, project))
    for url, files in (
        (f"/api/flows/{flow.id}", [cover]),
        (f"/api/help/articles/{article.id}", [inside, cover]),
    ):
        assert (await api_client.delete(url)).status_code == 204, url
        queued.assert_awaited_once_with("delete_media_job", files)
        queued.reset_mock()


async def test_a_picture_in_use_anywhere_is_never_deleted(db_session: AsyncSession) -> None:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.flush()
    pid = project.id
    db_session.add_all([
        ProjectUpdate(project_id=pid, title="a", image_url=_pic("cover"), created_at_ms=1,
                      updated_at_ms=1),
        ProjectUpdate(project_id=pid, title="b", body_html=f'<img src="{_pic("body")}">',
                      created_at_ms=1, updated_at_ms=1),
        WebsiteBanner(project_id=pid, name="c", design={"link_url": _pic("banner")},
                      created_at_ms=1, updated_at_ms=1),
        KnowledgeItem(project_id=pid, kind="qa", question="q", answer=f"See {_pic('answer')}",
                      updated_at_ms=1),
        SavedReply(project_id=pid, title="d", text=_pic("saved")),
        AppSetting(key="user_avatar:x", value=_pic("avatar")),
    ])
    await db_session.commit()
    for name in ("cover", "body", "banner", "answer", "saved", "avatar"):
        assert await cleanup.still_used(db_session, _pic(name)), name
    assert not await cleanup.still_used(db_session, _pic("nowhere"))


async def test_old_alerts_and_bot_records_are_forgotten(db_session: AsyncSession) -> None:
    project = Project(name="Shop")
    db_session.add(project)
    await db_session.flush()
    now, day = 1_000 * DAY_MS, DAY_MS
    for sid, read, age in (
        ("read-new", True, 59), ("read-old", True, 61),
        ("unread-61", False, 61), ("unread-old", False, 181),
    ):
        db_session.add(Notification(username="admin", project_id=project.id, kind="message",
                                    subscriber_id=sid, title="t", is_read=read,
                                    created_at_ms=now - age * day))
    for sid, age in (("kept", 181), ("gone", 201)):
        db_session.add(BotReplyLog(project_id=project.id, kind="answer", source="qa",
                                   channel="web", subscriber_id=sid, created_at_ms=now - age * day))
    await db_session.commit()
    await prune_notifications(db_session, now)
    await prune_bot_replies(db_session, now)
    left = await db_session.scalars(select(Notification.subscriber_id))
    assert sorted(left.all()) == ["read-new", "unread-61"]
    assert (await db_session.scalars(select(BotReplyLog.subscriber_id))).all() == ["kept"]


async def test_many_files_are_deleted_a_part_at_a_time(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checking hundreds at once runs out of time on a big database, and then none would go."""
    from contextlib import asynccontextmanager

    from app.workers import tasks

    @asynccontextmanager
    async def session() -> Any:
        yield db_session

    looked: list[int] = []

    async def delete_some(_db: Any, urls: list[str], *, failed: list[str]) -> int:
        looked.append(len(urls))
        return len(urls)

    monkeypatch.setattr(tasks, "AsyncSessionLocal", session)
    monkeypatch.setattr(tasks, "delete_unused_media", delete_some)
    pool = AsyncMock()
    left = [_pic(str(n)) for n in range(250)]
    while left:
        pool.reset_mock()
        await tasks.delete_media_job({"redis": pool}, left)
        left = pool.enqueue_job.await_args.args[1] if pool.enqueue_job.await_count else []
    assert looked == [100, 100, 50]
