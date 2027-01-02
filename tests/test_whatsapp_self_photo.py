"""What is sent from the phone itself shows the linked WhatsApp account's name and photo."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Project
from app.services import whatsapp as wa
from app.services.media import cleanup, contact_photo
from tests.test_whatsapp import EVENT, SECRET, _login, _msg, arq_pool, wa_project, wa_secret  # noqa: F401

H = {"x-whatsapp-secret": SECRET}
PHOTO = "https://pps.whatsapp.net/v/me.jpg?oe=1"


@pytest.fixture(autouse=True)
def storage(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    mocks = {
        "_download": AsyncMock(return_value=b"jpg"),
        "_upload": AsyncMock(side_effect=["https://cdn.test/1.jpg", "https://cdn.test/2.jpg"]),
        "delete": AsyncMock(return_value=1),
    }
    monkeypatch.setattr(contact_photo, "configure_cloudinary", lambda: True)
    monkeypatch.setattr(contact_photo, "_download", mocks["_download"])
    monkeypatch.setattr(contact_photo, "_upload", mocks["_upload"])
    monkeypatch.setattr(wa, "delete_unused_media", mocks["delete"])
    return mocks


async def _event(api: AsyncClient, p: Project, **data: Any) -> None:
    r = await api.post(EVENT, json={"project_id": p.id, **data}, headers=H)
    assert r.status_code == 200


async def _senders(api: AsyncClient) -> dict[str, Any]:
    rows = (await api.get("/api/inbox/threads/wa:919811112222")).json()["messages"]
    return {m["text"]: m["agent"] for m in rows}


async def test_phone_messages_show_the_whatsapp_account(
    api_client: AsyncClient, wa_project: Project, arq_pool: Any, storage: dict[str, AsyncMock]  # noqa: F811
) -> None:
    await api_client.post(EVENT, json=_msg(wa_project, text="hello"), headers=H)
    await api_client.post(EVENT, json=_msg(wa_project, id="p", text="from me", from_me=True), headers=H)
    await _login(api_client, wa_project)
    assert (await _senders(api_client))["from me"] == {
        "name": "Phone", "initials": "P", "avatar_url": None,
    }
    linked = {"type": "status", "status": "linked", "self_number": "919800000000"}
    await _event(api_client, wa_project, **linked, self_name="Rudra Work")
    for _ in range(2):  # the same picture is copied once
        await _event(api_client, wa_project, type="self_photo", url=PHOTO)
    assert storage["_upload"].await_count == 1
    senders = await _senders(api_client)
    assert senders["from me"] == {
        "name": "Rudra Work · Phone", "initials": "RW", "avatar_url": "https://cdn.test/1.jpg",
    }
    assert senders["hello"] is None


async def test_the_old_photo_goes_when_it_changes_or_the_phone_does(
    api_client: AsyncClient, db_session: AsyncSession, wa_project: Project,  # noqa: F811
    storage: dict[str, AsyncMock],
) -> None:
    await _event(api_client, wa_project, type="self_photo", url=PHOTO)
    await _event(api_client, wa_project, type="self_photo", url=PHOTO.replace("me", "new"))
    assert storage["delete"].await_args is not None
    assert storage["delete"].await_args.args[1] == ["https://cdn.test/1.jpg"]
    await db_session.refresh(wa_project)
    assert await cleanup.still_used(db_session, "https://cdn.test/2.jpg")
    await _event(api_client, wa_project, type="self_photo", url="", name="Rudra")
    await _event(api_client, wa_project, type="status", status="off")
    await db_session.refresh(wa_project)
    shown = wa.phone_sender(wa_project)  # disconnected: what was sent before keeps its face
    assert (shown["name"], shown["avatar_url"]) == ("Rudra · Phone", "https://cdn.test/2.jpg")
    await _event(
        api_client, wa_project, type="status", status="linked", self_number="917700000000"
    )
    assert storage["delete"].await_args.args[1] == ["https://cdn.test/2.jpg"]
    await db_session.refresh(wa_project)
    assert "self_photo" not in wa_project.whatsapp_settings


async def test_only_whatsapps_own_picture_server_is_opened(
    api_client: AsyncClient, wa_project: Project, storage: dict[str, AsyncMock]  # noqa: F811
) -> None:
    for url in ("http://pps.whatsapp.net/a", "https://evil.test/a.jpg", "https://localhost/a"):
        await _event(api_client, wa_project, type="self_photo", url=url)
    storage["_download"].assert_not_awaited()
