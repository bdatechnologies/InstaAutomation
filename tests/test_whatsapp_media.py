"""WhatsApp photos, videos, voice notes and files show in the Inbox, in place of the note."""

import time
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import whatsapp as wa
from app.services.media import attachments
from app.services.notifications import _WHATSAPP_NOTE
from tests.test_whatsapp import EVENT, SECRET, _login, _msg, arq_pool, wa_project, wa_secret  # noqa: F401

H = {"x-whatsapp-secret": SECRET}
MEDIA = "/api/internal/whatsapp/media"
URL = "https://res.cloudinary.com/x/image/upload/v1/a.jpg"


def note(what: str = "photo") -> str:
    return f"(Sent a {what} on WhatsApp. Open WhatsApp on the phone to see it.)"


@pytest.fixture(autouse=True)
def storage(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    up = AsyncMock(return_value=URL)
    monkeypatch.setattr(attachments, "upload_bytes_to_cloudinary", up)
    return up


async def _send(api: AsyncClient, p: Project, mid: str, mime: str = "image/jpeg", **q: str) -> Any:
    params = {"project_id": str(p.id), "id": mid, "mime": mime, **q}
    return await api.post(MEDIA, params=params, content=b"bytes", headers=H)


async def _message(db: AsyncSession, mid: str) -> Message | None:
    db.expire_all()
    return await db.scalar(select(Message).where(Message.mid == mid))


async def test_photos_from_both_sides_replace_the_note(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any  # noqa: F811
) -> None:
    await api_client.post(EVENT, json=_msg(wa_project, id="a", text=note()), headers=H)
    words = f"{note()}\n\nis this right?"
    await api_client.post(EVENT, json=_msg(wa_project, id="b", text=words, from_me=True), headers=H)
    for mid in ("a", "b"):
        assert (await _send(api_client, wa_project, mid)).json() == {"saved": True}
    saved = await db_session.scalars(select(Message).execution_options(populate_existing=True))
    rows = {m.mid: m for m in saved.all()}
    theirs, ours = rows["a"], rows["b"]
    assert (theirs.text, ours.text) == ("", "is this right?")
    assert theirs.attachments == [{"type": "image", "url": URL, "size": 5}]
    assert ours.attachments[0]["url"] == URL
    assert (await _send(api_client, wa_project, "a")).json() == {"saved": False}  # once only


@pytest.mark.parametrize(
    ("what", "mime", "name", "kind"),
    [
        ("voice note", "audio/ogg; codecs=opus", "", "audio"),
        ("video", "video/mp4", "", "video"),
        ("sticker", "image/webp", "", "image"),
        ("file", "application/pdf", "Bill.pdf", "file"),
    ],
)
async def test_other_kinds(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    what: str, mime: str, name: str, kind: str,
) -> None:
    await api_client.post(EVENT, json=_msg(wa_project, text=note(what)), headers=H)
    assert (await _send(api_client, wa_project, "wamid-1", mime, name=name)).json()["saved"]
    m = await _message(db_session, "wamid-1")
    assert m is not None and m.attachments[0]["type"] == kind
    assert m.attachments[0].get("name", "") == name


@pytest.mark.parametrize(
    ("words", "mime", "name", "shown", "text"),
    [
        ("@99@BDG_1520.PDF", "application/pdf", "", "@99@BDG_1520.PDF", ""),
        ("@99@BDG_1520.PDF", "application/pdf", "@99@BDG_1520.PDF", "@99@BDG_1520.PDF", ""),
        ("@99@BDG_1520.PDF", "application/octet-stream", "", "@99@BDG_1520.PDF", ""),
        ("please check", "application/pdf", "", "Document.pdf", "please check"),
        ("please check", "application/pdf", "Bill.pdf", "Bill.pdf", "please check"),
        ("", "application/pdf", "Bill", "Bill.pdf", ""),
        ("virus.exe", "application/x-msdownload", "", None, "virus.exe"),
        ("", "application/pdf", "virus.exe", None, ""),
    ],
)
async def test_a_file_without_its_name_is_kept_and_named_once(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    words: str, mime: str, name: str, shown: str | None, text: str,
) -> None:
    sent = f"{note('file')}\n\n{words}".strip()
    await api_client.post(EVENT, json=_msg(wa_project, id="d", text=sent), headers=H)
    got = await _send(api_client, wa_project, "d", mime, name=name)
    assert got.json() == {"saved": shown is not None}
    row = await _message(db_session, "d")
    assert row is not None
    if shown is None:
        assert (row.text, row.attachments or []) == (sent, [])
    else:
        assert (row.text, row.attachments[0]["name"]) == (text, shown)


async def test_private_chats_and_strangers_get_nothing(
    api_client: AsyncClient, wa_project: Project, arq_pool: Any, storage: AsyncMock  # noqa: F811
) -> None:
    await api_client.post(EVENT, json=_msg(wa_project, id="f", text=note(), from_me=True), headers=H)
    q = {"project_id": str(wa_project.id), "id": "f"}
    assert (await api_client.get(MEDIA, params=q, headers=H)).json() == {"wanted": False}
    assert (await _send(api_client, wa_project, "f")).json() == {"saved": False}
    assert (await api_client.get(MEDIA, params=q)).status_code == 401
    assert (await api_client.post(MEDIA, params={**q, "mime": "image/png"})).status_code == 401
    storage.assert_not_awaited()


async def test_the_note_stays_when_the_file_cannot_be_kept(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    storage: AsyncMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await api_client.post(EVENT, json=_msg(wa_project, text=note("file")), headers=H)
    for mime, name in (("application/x-msdownload", "a.exe"), ("image/svg+xml", "a.svg")):
        assert (await _send(api_client, wa_project, "wamid-1", mime, name=name)).json() == {
            "saved": False
        }
    monkeypatch.setattr(wa, "CHAT_FILES_PER_DAY", 0)
    assert (await _send(api_client, wa_project, "wamid-1")).json() == {"saved": False}
    storage.assert_not_awaited()
    m = await _message(db_session, "wamid-1")
    assert m is not None and m.text == note("file") and not m.attachments


async def test_a_chat_deleted_during_the_upload_leaves_no_file(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    storage: AsyncMock,
) -> None:
    await api_client.post(EVENT, json=_msg(wa_project, text=note()), headers=H)

    async def deleted(*_a: Any, **_k: Any) -> str:
        m = await db_session.scalar(select(Message).where(Message.mid == "wamid-1"))
        await db_session.delete(m)
        await db_session.commit()
        return URL

    storage.side_effect = deleted
    assert (await _send(api_client, wa_project, "wamid-1")).json() == {"saved": False}
    arq_pool.enqueue_job.assert_awaited_once_with("delete_media_job", [URL])


async def test_photos_that_never_came_are_asked_for_when_linked(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project  # noqa: F811
) -> None:
    now = int(time.time() * 1000)
    db_session.add(Lead(project_id=wa_project.id, subscriber_id="wa:1", channel="whatsapp"))
    for mid, text, at in (
        ("new", note(), now), ("old", note(), now - 9 * wa.DAY_MS), ("text", "hi", now),
        ("place", note("location"), now),
    ):
        db_session.add(Message(
            project_id=wa_project.id, subscriber_id="wa:1", role="lead", text=text, mid=mid,
            created_at_ms=at,
        ))
    await db_session.commit()
    with patch.object(wa, "_call", AsyncMock(return_value={})) as call:
        assert await wa.request_missing_media(db_session, wa_project) == 1
    call.assert_awaited_once_with("POST", f"/sessions/{wa_project.id}/media", {"ids": ["new"]})


def test_the_bell_says_it_shorter() -> None:
    assert _WHATSAPP_NOTE.sub(r"\1", note()) == "Sent a photo"
    assert _WHATSAPP_NOTE.sub(r"\1", "hello (Sent)") == "hello (Sent)"


async def test_inbox_photos_go_out_as_photos(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "CLOUDINARY_CLOUD_NAME", "x")
    await api_client.post(EVENT, json=_msg(wa_project), headers=H)
    await _login(api_client, wa_project)
    ours = "https://res.cloudinary.com/x/image/upload/v1/instaflow/inbox/a.jpg"
    url = "/api/inbox/threads/wa:919811112222/reply"
    with patch.object(wa, "_call", AsyncMock(return_value={"ok": True, "id": "s1"})) as call:
        r = await api_client.post(url, json={"text": "look", "attachment_url": ours})
        assert r.status_code == 200, r.text
        assert call.await_args is not None
        assert call.await_args.args[1].endswith("/sendfile")
        assert call.await_args.args[2] == {
            "chat": "919811112222@c.us", "text": "look", "url": ours, "name": "",
        }
        call.reset_mock()
        long = {"text": "x" * 1025, "attachment_url": ours}
        assert "Send the file first" in (await api_client.post(url, json=long)).json()["detail"]
        call.assert_not_awaited()
        call.return_value = {"ok": True, "id": "s2"}
        await api_client.post(url, json={"text": "", "attachment_url": "https://shop.test/a.jpg"})
        assert call.await_args.args[1].endswith("/send")
        assert "https://shop.test/a.jpg" in call.await_args.args[2]["text"]


@pytest.mark.parametrize(
    "first", ["📍 Location", "📍 Live location (where it started)", "👤 Contact", "👤 Contacts"]
)
async def test_a_location_or_contact_is_for_a_person_not_the_bot(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project, arq_pool: Any,  # noqa: F811
    first: str,
) -> None:
    text = f"{first}\nhttps://www.google.com/maps?q=23.250000,87.071235"
    await api_client.post(EVENT, json=_msg(wa_project, id="loc", text=text), headers=H)
    row = await _message(db_session, "loc")
    lead = await db_session.scalar(select(Lead))
    assert row is not None and row.text == text
    assert lead is not None and lead.needs_human is True
    assert not [c for c in arq_pool.enqueue_job.call_args_list if "bot" in str(c.args[0])]
