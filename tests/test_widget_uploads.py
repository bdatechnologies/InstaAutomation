"""Visitors can send photos and documents from the chat widget, safely."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project

SITE = "https://shop.example.com"
CLOUD = "demo-cloud"
VISITOR_PDF = f"https://res.cloudinary.com/{CLOUD}/raw/upload/v1/instaflow/visitors/bill-ab12.pdf"
TEAM_FILE = f"https://res.cloudinary.com/{CLOUD}/image/upload/v1/instaflow/assets/promo.png"


@pytest.fixture(autouse=True)
def cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "CLOUDINARY_CLOUD_NAME", CLOUD)


@pytest.fixture
async def visitor(api_client: AsyncClient, db_session: AsyncSession) -> str:
    db_session.add(Project(name="Shop", widget_key="key123", widget_origins=[SITE]))
    await db_session.commit()
    res = await api_client.post(
        "/api/widget/key123/session", json={"token": None}, headers={"Origin": SITE}
    )
    return str(res.json()["token"])


PHOTO = f"https://res.cloudinary.com/{CLOUD}/image/upload/v1/instaflow/visitors/cup.jpg"
VIDEO = f"https://res.cloudinary.com/{CLOUD}/video/upload/v1/instaflow/visitors/clip.mp4"
UPLOAD = "app.services.media.attachments.upload_bytes_to_cloudinary"


@pytest.fixture(autouse=True)
def no_minute_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The per-minute limits have their own test."""
    monkeypatch.setattr("app.api.routes.widget.VISITOR_UPLOADS_PER_MINUTE", 1000)
    monkeypatch.setattr("app.api.routes.widget.IP_UPLOADS_PER_MINUTE", 1000)
    monkeypatch.setattr("app.api.routes.widget.IP_SESSIONS_PER_MINUTE", 1000)


async def _session(client: AsyncClient, **body: Any) -> dict[str, Any]:
    res = await client.post("/api/widget/key123/session", json=body, headers={"Origin": SITE})
    assert res.status_code == 200
    return dict(res.json())


async def _upload(
    client: AsyncClient,
    token: str,
    content: bytes = b"photo",
    *,
    name: str = "cup.jpg",
    kind: str = "image/jpeg",
    url: str = PHOTO,
    ask: str | None = None,
    raw: bool = False,
) -> Any:
    if not raw:  # what a real file of this kind starts with
        content = {"image": b"\xff\xd8\xff", "application": b"%PDF-"}.get(kind.split("/")[0], b"") + content
    fake = AsyncMock(return_value=url)
    with patch(UPLOAD, new=fake):
        res = await client.post(
            f"/api/widget/upload/video/{ask}" if ask and kind.startswith("video/") else "/api/widget/upload",
            data={"token": token, **({"ask": ask} if ask else {})},
            files={"file": (name, content, kind)},
            headers={"Origin": SITE},
        )
    res.stored = fake.await_count  # type: ignore[attr-defined]
    return res


async def _send(client: AsyncClient, token: str, attachment: dict[str, Any] | None = None) -> Any:
    return await client.post(
        "/api/widget/messages",
        json={"token": token, "text": "" if attachment else "hi", "attachment": attachment},
        headers={"Origin": SITE},
    )


async def _settings(db: AsyncSession, **values: Any) -> None:
    project = await db.scalar(select(Project))
    assert project is not None
    project.widget_settings = {**(project.widget_settings or {}), **values}
    await db.commit()


async def _ask(client: AsyncClient, db: AsyncSession, headers: dict[str, str], kind: str) -> str:
    """A teammate presses "Ask for..." in the only chat there is."""
    lead = await db.scalar(select(Lead))
    assert lead is not None
    res = await client.post(
        f"/api/inbox/threads/{lead.subscriber_id}/reply",
        json={"text": "", "ask_file": kind},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    msg = await db.scalar(select(Message).where(Message.role == "agent").order_by(Message.id.desc()))
    assert msg is not None
    return str(msg.attachments[-1]["ask"])


@pytest.fixture
async def headers(api_client: AsyncClient, db_session: AsyncSession, visitor: str) -> dict[str, str]:
    """Signed in as the team."""
    s = get_settings()
    await api_client.post(
        "/api/auth/login", json={"username": s.ADMIN_USERNAME, "password": s.ADMIN_PASSWORD}
    )
    project = await db_session.scalar(select(Project).where(Project.widget_key == "key123"))
    assert project is not None
    return {"X-Project-Id": str(project.id)}


async def test_visitor_uploads_photos_but_nothing_else(api_client: AsyncClient, visitor: str) -> None:
    ok = await _upload(api_client, visitor)
    assert ok.status_code == 200
    body = ok.json()
    assert (body["type"], body["name"], body["url"]) == ("image", "cup.jpg", PHOTO)
    assert body["photos"] == {"left": 4, "limit": 5}
    for name, kind in (
        ("bill.pdf", "application/pdf"),
        ("setup.exe", "application/octet-stream"),
        ("clip.mp4", "video/mp4"),
        ("x.svg", "image/svg+xml"),
    ):
        res = await _upload(api_client, visitor, name=name, kind=kind)
        assert res.status_code == 400 and res.stored == 0
    big = await _upload(api_client, visitor, b"x" * (10 * 1024 * 1024 + 1))
    assert big.status_code == 400 and "under 10 MB" in big.json()["detail"]


async def test_new_chats_give_no_new_photos(api_client: AsyncClient, visitor: str) -> None:
    for n in range(5):
        assert (await _upload(api_client, visitor, b"%d" % n)).status_code == 200
    full = await _upload(api_client, visitor, b"six")
    assert full.status_code == 400 and full.stored == 0 and "our team" in full.json()["detail"]
    token = visitor
    for n in range(3):
        new = await _session(api_client, token=token, new_conversation=True)
        token = new["token"]
        assert new["photos"]["left"] == 0
        assert (await _upload(api_client, token, b"new%d" % n)).status_code == 400
    # Typing another name and email doesn't make them someone new either.
    named = await _session(
        api_client, token=token, contact={"name": "Other", "email": "other@example.com"}
    )
    assert named["photos"]["left"] == 0
    assert (await _send(api_client, token)).status_code == 200  # writing still works


async def test_deleting_every_chat_gives_no_new_photos(
    api_client: AsyncClient, visitor: str
) -> None:
    first = await _session(api_client, token=visitor)
    for n in range(5):
        await _upload(api_client, visitor, b"%d" % n)
    await api_client.post(
        "/api/widget/session/delete", json={"token": visitor}, headers={"Origin": SITE}
    )
    again = await _session(api_client, token=None, person=first["person"])
    assert again["visitor_id"] != first["visitor_id"]
    assert again["photos"]["left"] == 0
    assert (await _upload(api_client, again["token"], b"x")).status_code == 400
    # A made-up mark is ignored, and the mark opens no chat.
    assert (await _session(api_client, token=None, person="a.b"))["photos"]["left"] == 5
    assert (await _session(api_client, token=first["person"]))["messages"] == []


async def test_many_uploads_at_once_cannot_slip_through(
    api_client: AsyncClient, visitor: str, db_session: AsyncSession, fake_redis: Any
) -> None:
    from app.services import photo_limits as pl

    project = await db_session.scalar(select(Project))
    assert project is not None
    results = await asyncio.gather(
        *(pl.take_photo(project, None, "p1", "9.9.9.9") for _ in range(30)), return_exceptions=True
    )
    assert sum(not isinstance(r, Exception) for r in results) == 5
    assert (await pl.photo_state(project, None, "p1"))["used"] == 5


async def test_failed_upload_costs_nothing(api_client: AsyncClient, visitor: str) -> None:
    with patch(UPLOAD, new=AsyncMock(side_effect=RuntimeError("down"))):
        res = await api_client.post(
            "/api/widget/upload",
            data={"token": visitor},
            files={"file": ("a.jpg", b"\xff\xd8\xff", "image/jpeg")},
            headers={"Origin": SITE},
        )
    assert res.status_code == 503
    assert (await _session(api_client, token=visitor))["photos"]["left"] == 5


async def test_same_photo_is_stored_once(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str
) -> None:
    first = await _upload(api_client, visitor)
    again = await _upload(api_client, visitor)  # the message never went out: a free retry
    assert again.json()["url"] == PHOTO and again.stored == 0
    assert again.json()["photos"]["left"] == 4
    att = {"type": "image", "url": PHOTO, "size": 1}
    assert (await _send(api_client, visitor, att)).status_code == 200
    msg = await db_session.scalar(select(Message))
    assert msg is not None and msg.attachments[0]["size"] == first.json()["size"]  # not theirs
    third = await _upload(api_client, visitor)
    assert third.stored == 0 and third.json()["photos"]["left"] == 3
    await db_session.delete(msg)  # the chat was deleted, and the file with it
    await db_session.commit()
    assert (await _upload(api_client, visitor)).stored == 1


async def test_team_reply_gives_new_photos_until_the_day_is_full(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _settings(db_session, photo_limit=2, photo_day_limit=3)
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    for n in range(2):
        assert (await _upload(api_client, visitor, b"%d" % n)).status_code == 200
    assert (await _upload(api_client, visitor, b"x")).status_code == 400
    await db_session.refresh(lead)
    assert lead.needs_human is True
    base = f"/api/inbox/threads/{lead.subscriber_id}"
    await api_client.post(f"{base}/reply", json={"text": "Thanks!"}, headers=headers)
    assert (await _upload(api_client, visitor, b"y")).status_code == 200
    assert (await _upload(api_client, visitor, b"z")).status_code == 400  # 3 a day
    more = await api_client.post(f"{base}/photos", json={"limit": 6}, headers=headers)
    assert (more.json()["left"], more.json()["custom"]) == (5, True)  # the day no longer counts
    other = await _session(api_client, token=visitor, new_conversation=True)
    assert other["photos"] == {"left": 0, "limit": 2}  # allowed in that one chat only
    for n in range(5):
        assert (await _upload(api_client, visitor, b"more%d" % n)).status_code == 200
    assert (await _upload(api_client, visitor, b"seven")).status_code == 400
    back = (await api_client.post(f"{base}/photos", json={"limit": 2}, headers=headers)).json()
    assert (back["custom"], back["left"], back["today"], back["day_limit"]) == (False, 0, 8, 3)


async def test_teammate_sets_the_photo_limit_of_one_chat(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    lead.metadata_json = {**(lead.metadata_json or {}), "photos_more": {"no_limit": True}}  # old
    await db_session.commit()
    base = f"/api/inbox/threads/{lead.subscriber_id}"

    async def put(limit: Any) -> dict[str, Any]:
        res = await api_client.post(f"{base}/photos", json={"limit": limit}, headers=headers)
        assert res.status_code == 200, res.text
        return dict(res.json())

    for n in range(3):
        assert (await _upload(api_client, visitor, b"%d" % n)).status_code == 200
    lower = await put(2)  # below what is used
    assert (lower["used"], lower["limit"], lower["left"]) == (3, 2, 0)
    assert (lower["usual"], lower["custom"]) == (5, True)
    assert (await _upload(api_client, visitor, b"no")).status_code == 400
    assert (await put(4))["left"] == 1
    assert (await _upload(api_client, visitor, b"yes")).status_code == 200
    assert (await _upload(api_client, visitor, b"no2")).status_code == 400

    # It stays after a reply, which gives new photos as always.
    await api_client.post(f"{base}/reply", json={"text": "Thanks!"}, headers=headers)
    shown = (await api_client.get(base, headers=headers)).json()["lead"]["photos"]
    assert (shown["used"], shown["limit"], shown["left"], shown["custom"]) == (0, 4, 4, True)

    none = await put(0)
    assert (none["left"], none["limit"], none["custom"]) == (0, 0, True)
    refused = await _upload(api_client, visitor, b"zero")
    assert refused.status_code == 400 and refused.stored == 0
    assert "after they reply" not in refused.json()["detail"]
    other = await _session(api_client, token=visitor, new_conversation=True)
    assert other["photos"] == {"left": 5, "limit": 5}

    usual = await put(5)
    assert (usual["limit"], usual["left"], usual["custom"]) == (5, 5, False)
    await db_session.refresh(lead)
    assert "photo_limit" not in (lead.metadata_json or {})
    await _settings(db_session, photo_limit=7)  # it follows the project again
    assert (await _session(api_client, token=visitor))["photos"]["limit"] == 7


async def test_only_a_raised_chat_passes_the_connection_limit(
    api_client: AsyncClient,
    db_session: AsyncSession,
    visitor: str,
    headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    url = f"/api/inbox/threads/{lead.subscriber_id}/photos"
    monkeypatch.setattr("app.services.photo_limits.CONNECTION_PHOTOS_PER_DAY", 0)
    for limit, status in ((4, 400), (6, 200), (5, 400)):
        await api_client.post(url, json={"limit": limit}, headers=headers)
        assert (await _upload(api_client, visitor, b"%d" % limit)).status_code == status
    monkeypatch.setattr("app.services.photo_limits.PROJECT_PHOTOS_PER_DAY", 1)
    await api_client.post(url, json={"limit": 100}, headers=headers)
    assert (await _upload(api_client, visitor, b"project")).status_code == 400


async def test_photo_limit_refuses_bad_numbers_and_strangers(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    url = f"/api/inbox/threads/{lead.subscriber_id}/photos"
    bad: list[dict[str, Any]] = [
        {}, {"no_limit": True}, *({"limit": v} for v in (-1, 101, 2.5, 5.0, "5", True, None)),
    ]
    for body in bad:
        assert (await api_client.post(url, json=body, headers=headers)).status_code == 422, body
    # A teammate of the project who may not see this chat.
    with patch("app.api.routes.inbox.lead_visible", return_value=False):
        assert (await api_client.post(url, json={"limit": 9}, headers=headers)).status_code == 404
    # A teammate of no project, and someone signed out.
    login = {"username": "priya", "password": "secret-password"}
    made = await api_client.post(
        "/api/team", json={**login, "display_name": "Priya", "project_ids": []}
    )
    assert made.status_code == 201, made.text
    await api_client.post("/api/auth/logout")
    assert (await api_client.post(url, json={"limit": 9}, headers=headers)).status_code == 401
    assert (await api_client.post("/api/auth/login", json=login)).status_code == 200
    assert (await api_client.post(url, json={"limit": 9}, headers=headers)).status_code == 403
    assert (await _session(api_client, token=visitor))["photos"] == {"left": 5, "limit": 5}


async def test_connection_and_project_limits(
    api_client: AsyncClient, visitor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.photo_limits.CONNECTION_PHOTOS_PER_DAY", 2)
    for n in range(2):  # a cleared browser: someone new each time
        fresh = await _session(api_client, token=None)
        assert (await _upload(api_client, fresh["token"], b"%d" % n)).status_code == 200
    fresh = await _session(api_client, token=None)
    res = await _upload(api_client, fresh["token"], b"x")
    assert res.status_code == 400 and "describe it" in res.json()["detail"]
    assert (await _session(api_client, token=fresh["token"]))["photos"]["left"] == 5
    monkeypatch.setattr("app.services.photo_limits.CONNECTION_PHOTOS_PER_DAY", 60)
    monkeypatch.setattr("app.services.photo_limits.PROJECT_PHOTOS_PER_DAY", 2)
    assert (await _upload(api_client, fresh["token"], b"y")).status_code == 400


async def test_switched_off_and_blocked(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    await _settings(db_session, show_attachments=False)
    assert (await _upload(api_client, visitor)).status_code == 400
    assert (await _send(api_client, visitor, {"type": "image", "url": PHOTO})).status_code == 400
    base = f"/api/inbox/threads/{lead.subscriber_id}"
    off = await api_client.post(f"{base}/reply", json={"ask_file": "pdf"}, headers=headers)
    assert off.status_code == 400
    await _settings(db_session, show_attachments=True)
    await api_client.post(f"{base}/block", json={"blocked": True}, headers=headers)
    new = await _session(api_client, token=visitor, new_conversation=True)
    for token in (visitor, new["token"]):
        assert (await _upload(api_client, token)).status_code == 400
    await api_client.post(f"{base}/block", json={"blocked": False}, headers=headers)
    assert (await _upload(api_client, new["token"])).status_code == 200


@pytest.mark.parametrize(
    ("kind", "name", "mime", "url"),
    [
        ("pdf", "bill.pdf", "application/pdf", VISITOR_PDF),
        ("video", "clip.mp4", "video/mp4", VIDEO),
    ],
)
async def test_file_the_team_asked_for(
    api_client: AsyncClient,
    db_session: AsyncSession,
    visitor: str,
    headers: dict[str, str],
    kind: str,
    name: str,
    mime: str,
    url: str,
) -> None:
    await _send(api_client, visitor)
    ask = await _ask(api_client, db_session, headers, kind)
    data = b"x" * (12 * 1024 * 1024 if kind == "video" else 100)
    wrong = await _upload(api_client, visitor, ask=ask)  # a photo
    assert wrong.status_code == 400
    res = await _upload(api_client, visitor, data, name=name, kind=mime, url=url, ask=ask)
    assert res.status_code == 200, res.text
    att = {k: res.json()[k] for k in ("type", "url", "name", "size", "ask")}
    assert (await _send(api_client, visitor, {**att, "ask": None})).status_code == 400
    assert (await _send(api_client, visitor, att)).status_code == 200
    # One request, one file. Another chat can't use the request.
    twice = await _upload(api_client, visitor, b"2", name=name, kind=mime, url=url, ask=ask)
    assert twice.status_code == 400 and "already sent" in twice.json()["detail"]
    other = await _session(api_client, token=None)
    res = await _upload(api_client, other["token"], b"3", name=name, kind=mime, url=url, ask=ask)
    assert res.status_code == 400 and res.stored == 0


async def test_big_uploads_need_an_open_request(api_client: AsyncClient, visitor: str) -> None:
    res = await _upload(
        api_client, visitor, b"x" * 100, name="a.mp4", kind="video/mp4", ask="0123456789abcdef"
    )
    assert res.status_code == 400 and "open any more" in res.json()["detail"]


async def test_asked_photo_comes_through_when_all_are_used(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _settings(db_session, photo_limit=1, photo_day_limit=1)
    await _send(api_client, visitor)
    assert (await _upload(api_client, visitor, b"1")).status_code == 200
    ask = await _ask(api_client, db_session, headers, "photo")
    assert (await _upload(api_client, visitor, b"2")).status_code == 400
    assert (await _upload(api_client, visitor, b"2", ask=ask)).status_code == 200
    for bad in ("nope", "%", "_", ""):
        assert (await _upload(api_client, visitor, b"3", ask=bad or "x")).status_code == 400


async def test_request_tries_are_limited(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _send(api_client, visitor)
    ask = await _ask(api_client, db_session, headers, "pdf")
    done = [
        (
            await _upload(
                api_client, visitor, b"%d" % n, name="a.pdf", kind="application/pdf",
                url=VISITOR_PDF, ask=ask,
            )
        ).status_code
        for n in range(12)
    ]
    assert done == [200] * 10 + [400] * 2


async def test_chat_details_show_storage_and_photos(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    res = await _upload(api_client, visitor, b"12345")
    att = {k: res.json()[k] for k in ("type", "url", "size")}
    await _send(api_client, visitor, att)
    await _send(api_client, visitor, att)  # the same file again takes no more room
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    thread = await api_client.get(f"/api/inbox/threads/{lead.subscriber_id}", headers=headers)
    shown = thread.json()["lead"]
    assert shown["storage"] == {"files": 1, "bytes": 8}
    assert (shown["photos"]["used"], shown["photos"]["limit"]) == (1, 5)


async def test_signed_in_customer_is_one_person_on_every_device(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str
) -> None:
    from app.core.security import widget_identity_hash

    project = await db_session.scalar(select(Project))
    assert project is not None
    project.widget_secret = "s3cret"
    await db_session.commit()
    user = {"email": "a@example.com", "hash": widget_identity_hash("s3cret", "a@example.com")}
    one = await _session(api_client, token=None, user=user)
    await _upload(api_client, one["token"])
    two = await _session(api_client, token=None, user=user, new_conversation=True)
    assert two["photos"]["left"] == 4


def test_bot_knows_when_a_photo_helps() -> None:
    from app.services.photo_limits import shows_a_problem

    for text in ("My cup arrived BROKEN!", "it isn’t working", "Wrong item, please help",
                 "payment failed", "mera cup toot gaya hai"):  # fmt: skip
        assert shows_a_problem(text), text
    for text in ("What are your prices?", "unbroken chain", "Is Sunday a working day?"):
        assert not shows_a_problem(text), text


async def test_visitor_file_message_needs_a_person(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str
) -> None:
    pool = MagicMock()
    pool.enqueue_job = AsyncMock()
    transport: Any = api_client._transport
    await _upload(api_client, visitor, b"p" * 1197)
    transport.app.state.arq = pool

    res = await api_client.post(
        "/api/widget/messages",
        json={
            "token": visitor,
            "text": "",
            "attachment": {"type": "image", "url": PHOTO, "name": "cup.jpg", "size": 1200},
        },
        headers={"Origin": SITE},
    )
    assert res.status_code == 200
    msg = await db_session.scalar(select(Message).where(Message.role == "lead"))
    assert msg is not None and msg.text == ""
    assert msg.attachments == [
        {"type": "image", "url": PHOTO, "name": "cup.jpg", "size": 1200}
    ]
    lead = await db_session.scalar(select(Lead))
    assert lead is not None and lead.needs_human is True
    pool.enqueue_job.assert_not_awaited()  # the bot can't see photos


async def test_visitor_cannot_attach_other_files(api_client: AsyncClient, visitor: str) -> None:
    for url in (TEAM_FILE, "https://evil.example.com/x.pdf"):
        res = await api_client.post(
            "/api/widget/messages",
            json={"token": visitor, "text": "", "attachment": {"type": "image", "url": url}},
            headers={"Origin": SITE},
        )
        assert res.status_code == 400


async def test_team_deletes_a_photo_everywhere(
    api_client: AsyncClient,
    db_session: AsyncSession,
    visitor: str,
    headers: dict[str, str],
) -> None:
    await _send(api_client, visitor)
    att = {k: v for k, v in (await _upload(api_client, visitor)).json().items() if k in ("type", "url")}
    await _send(api_client, visitor, att)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    sub = lead.subscriber_id
    chat = f"/api/inbox/threads/{sub}"

    async def holding() -> list[Message]:
        rows = await db_session.scalars(
            select(Message).where(Message.role == "lead").order_by(Message.id)
        )
        return list(rows.all())

    text, photo = (m.id for m in await holding())
    await api_client.post(f"{chat}/pins", json={"message_id": photo, "duration": "always"}, headers=headers)
    await api_client.post(f"{chat}/stars", json={"message_id": photo}, headers=headers)
    assert (await api_client.get(chat, headers=headers)).json()["lead"]["storage"]["files"] == 1

    # Only a message with a file, only in its own chat.
    assert (await api_client.delete(f"{chat}/messages/{text}/files", headers=headers)).status_code == 404
    other = await _session(api_client, token=None)
    await _send(api_client, other["token"])
    elsewhere = await db_session.scalar(select(Lead.subscriber_id).where(Lead.subscriber_id != sub))
    res = await api_client.delete(f"/api/inbox/threads/{elsewhere}/messages/{photo}/files", headers=headers)
    assert res.status_code == 404

    cleanup = AsyncMock()
    with (
        patch("app.api.routes.inbox.schedule_media_cleanup", new=cleanup),
        patch("app.services.conversations.publish_inbox_event", new=AsyncMock()) as told,
    ):
        res = await api_client.delete(f"{chat}/messages/{photo}/files", headers=headers)
        assert res.status_code == 204
        again = await api_client.delete(f"{chat}/messages/{photo}/files", headers=headers)
        assert again.status_code == 404
    assert cleanup.await_args is not None and cleanup.await_args.args[1] == [PHOTO]
    told.assert_awaited_once()
    assert told.await_args is not None and told.await_args.args[3]["gone"] is True

    d = (await api_client.get(chat, headers=headers)).json()
    assert photo not in [m["id"] for m in d["messages"]]
    assert d["lead"]["storage"] == {"files": 0, "bytes": 0}
    assert d["lead"]["pinned_messages"] == [] and d["lead"]["starred_messages"] == []
    seen = await _session(api_client, token=visitor)
    assert not any(m["sources"] for m in seen["messages"] if m["role"] == "lead")
    # Deleting gives no new photos, and the same photo sent again is stored anew.
    assert seen["photos"]["left"] == 4
    assert (await _upload(api_client, visitor)).stored == 1


async def test_deleting_a_file_keeps_the_words(
    api_client: AsyncClient,
    db_session: AsyncSession,
    visitor: str,
    headers: dict[str, str],
) -> None:
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    msg = Message(
        project_id=lead.project_id,
        subscriber_id=lead.subscriber_id,
        role="agent",
        author="someone",
        text="Here it is",
        attachments=[{"type": "image", "url": TEAM_FILE}, {"type": "source", "url": "https://a.b"}],
        created_at_ms=1,
    )
    db_session.add(msg)
    await db_session.commit()
    url = f"/api/inbox/threads/{lead.subscriber_id}/messages/{msg.id}/files"
    # A teammate who isn't the manager can only delete what they sent.
    with patch("app.api.routes.inbox.viewer_manages", return_value=False):
        assert (await api_client.delete(url, headers=headers)).status_code == 403
        msg.author = get_settings().ADMIN_USERNAME
        await db_session.commit()
        assert (await api_client.delete(url, headers=headers)).status_code == 204
    await db_session.refresh(msg)
    assert msg.text == "Here it is"
    assert msg.attachments == [{"type": "source", "url": "https://a.b"}]


async def test_a_photo_is_known_by_what_is_in_it(api_client: AsyncClient, visitor: str) -> None:
    for content in (b"%PDF-1.7", b"<svg xmlns='x'>", b"MZ", b"", b"\0\0\0 ftypisom"):
        res = await _upload(api_client, visitor, content, raw=True)
        assert res.status_code == 400 and res.stored == 0
    for content in (b"\x89PNG\r\n", b"RIFF1234WEBPVP8", b"\0\0\0 ftypheic", b"GIF89a"):
        assert (await _upload(api_client, visitor, content, raw=True)).status_code == 200
    assert (await _session(api_client, token=visitor))["photos"]["left"] == 1


async def test_only_the_one_who_uploaded_a_file_can_send_it(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    att = {"type": "image", "url": PHOTO}
    assert (await _send(api_client, visitor, att)).status_code == 400
    await _send(api_client, visitor)
    ask = await _ask(api_client, db_session, headers, "photo")
    res = await _upload(api_client, visitor, ask=ask)
    assert res.json()["photos"]["left"] == 5
    other = await _session(api_client, token=None)
    assert (await _send(api_client, other["token"], att)).status_code == 400
    # Uploaded for a request (which costs nothing): it can't go out as an ordinary photo.
    assert (await _send(api_client, visitor, att)).status_code == 400
    again = await _upload(api_client, visitor)
    assert again.stored == 0 and again.json()["photos"]["left"] == 4
    assert (await _send(api_client, visitor, att)).status_code == 200


async def test_blocked_people_stay_blocked_in_a_new_chat(
    api_client: AsyncClient, db_session: AsyncSession, visitor: str, headers: dict[str, str]
) -> None:
    await _send(api_client, visitor)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None
    chat = f"/api/inbox/threads/{lead.subscriber_id}"
    await api_client.post(f"{chat}/block", json={"blocked": True}, headers=headers)
    new = await _session(api_client, token=visitor, new_conversation=True)
    second = await _session(api_client, token=visitor, new_conversation=True)
    await api_client.delete(chat, headers=headers)
    await _send(api_client, new["token"])
    again = await db_session.scalar(select(Lead))
    assert again is not None and again.status == "blocked"
    await _send(api_client, second["token"])
    # So the team sees it, and can let them back in from there: in all their chats.
    await api_client.post(
        f"/api/inbox/threads/{again.subscriber_id}/block", json={"blocked": False}, headers=headers
    )
    assert (await _upload(api_client, new["token"])).status_code == 200
    db_session.expire_all()
    assert set((await db_session.scalars(select(Lead.status))).all()) == {"active"}


async def test_merged_chats_never_share_file_links(
    db_session: AsyncSession, visitor: str
) -> None:
    from app.services.conversations import delete_files

    project = await db_session.scalar(select(Project))
    assert project is not None
    a = Lead(project_id=project.id, subscriber_id="web:a", channel="web")
    db_session.add_all([a, Lead(project_id=project.id, subscriber_id="web:b", channel="web")])
    await db_session.flush()
    theirs = Message(
        project_id=project.id, subscriber_id="web:b", role="lead", text="",
        attachments=[{"type": "image", "url": PHOTO}], created_at_ms=1,
    )
    db_session.add(theirs)
    await db_session.commit()
    with patch("app.services.conversations.publish_inbox_event", new=AsyncMock()) as told:
        assert await delete_files(db_session, a, theirs) == [PHOTO]
    sent = {c.args[1]: [f["url"] for f in c.args[3]["files"]] for c in told.await_args_list}
    assert sent == {"web:a": [], "web:b": [PHOTO]}


async def test_failed_cleanup_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from arq import Retry

    from app.workers import tasks

    async def down(_db: Any, urls: list[str], *, failed: list[str]) -> int:
        failed += urls
        return 0

    monkeypatch.setattr(tasks, "delete_unused_media", down)
    with pytest.raises(Retry):
        await tasks.delete_media_job({"job_try": 1}, [PHOTO])
    assert await tasks.delete_media_job({"job_try": 5}, [PHOTO]) == 0
