"""My account under pressure: whose phone gets alerts, broken pictures, things saved together."""

from typing import Any
from unittest.mock import patch

import cloudinary.exceptions
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.project import Project
from app.models.push import PushSubscription
from app.models.setting import AppSetting
from app.services.push import deliver_to_subs

PASSWORD = "secret-password"


async def _login(client: AsyncClient, name: str = "", password: str = "") -> None:
    s = get_settings()
    client.cookies.clear()
    r = await client.post(
        "/api/auth/login",
        json={"username": name or s.ADMIN_USERNAME, "password": password or s.ADMIN_PASSWORD},
    )
    assert r.status_code == 200, r.text


async def _alice(client: AsyncClient, project: Project) -> int:
    await _login(client)
    r = await client.post(
        "/api/team",
        json={"username": "alice", "display_name": "Alice", "password": PASSWORD,
              "project_ids": [project.id]},
    )
    assert r.status_code == 201
    return int(r.json()["id"])


def _endpoint(n: int) -> str:
    return f"https://fcm.googleapis.com/fcm/send/phone-{n}"


async def _alerts_on(client: AsyncClient, n: int = 1) -> None:
    r = await client.post(
        "/api/push/subscribe",
        json={"endpoint": _endpoint(n), "keys": {"p256dh": "A" * 40, "auth": "B" * 20}},
    )
    assert r.status_code == 200


async def _phones(db: AsyncSession) -> list[str]:
    rows = await db.scalars(select(PushSubscription.endpoint).order_by(PushSubscription.id))
    return list(rows.all())


async def test_signing_out_stops_alerts_on_that_phone_only(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _alice(api_client, project)
    await _login(api_client, "alice", PASSWORD)
    await _alerts_on(api_client, 1)
    await _alerts_on(api_client, 2)
    r = await api_client.post("/api/auth/logout", json={"push_endpoint": _endpoint(1)})
    assert r.status_code == 200
    assert await _phones(db_session) == [_endpoint(2)]


async def test_signing_out_cannot_stop_someone_elses_alerts(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    await _alice(api_client, project)
    await _alerts_on(api_client, 1)  # the admin's
    await _login(api_client, "alice", PASSWORD)
    await api_client.post("/api/auth/logout", json={"push_endpoint": _endpoint(1)})
    assert await _phones(db_session) == [_endpoint(1)]
    assert (await api_client.post("/api/auth/logout")).status_code == 200  # an older open page


@pytest.mark.parametrize("how", ["own", "admin", "off", "deleted"])
async def test_signed_out_everywhere_means_no_alerts(
    api_client: AsyncClient, db_session: AsyncSession, project: Project, how: str
) -> None:
    uid = await _alice(api_client, project)
    await _login(api_client, "alice", PASSWORD)
    await _alerts_on(api_client)
    if how == "own":
        r = await api_client.post(
            "/api/auth/password",
            json={"current_password": PASSWORD, "new_password": "another-password"},
        )
    else:
        await _login(api_client)
        if how == "deleted":
            r = await api_client.delete(f"/api/team/{uid}")
        else:
            change: dict[str, Any] = (
                {"password": "another-password"} if how == "admin" else {"is_active": False}
            )
            r = await api_client.patch(f"/api/team/{uid}", json=change)
    assert r.status_code in (200, 204), r.text
    assert await _phones(db_session) == []


async def test_an_ordinary_change_keeps_alerts(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    uid = await _alice(api_client, project)
    await _login(api_client, "alice", PASSWORD)
    await _alerts_on(api_client)
    await _login(api_client)
    await api_client.patch(f"/api/team/{uid}", json={"display_name": "Alice B"})
    assert await _phones(db_session) == [_endpoint(1)]


async def test_a_deleted_teammates_own_settings_go_too(
    api_client: AsyncClient, db_session: AsyncSession, project: Project
) -> None:
    uid = await _alice(api_client, project)
    keep = [f"chat_theme_in:{project.id}:uid:{uid}0", f"chat_theme_in:{project.id}:admin",
            f"tours_seen:uid:{uid}0"]
    gone = [f"chat_theme_in:{project.id}:uid:{uid}", f"tours_seen:uid:{uid}"]
    db_session.add_all([AppSetting(key=k, value="[]") for k in keep + gone])
    await db_session.commit()
    assert (await api_client.delete(f"/api/team/{uid}")).status_code == 204
    left = set((await db_session.scalars(select(AppSetting.key))).all())
    assert set(keep) <= left and not left & set(gone)


async def test_a_test_alert_that_never_left_is_not_called_sent(db_session: AsyncSession) -> None:
    sub = PushSubscription(
        username="admin", role="admin", endpoint=_endpoint(1), p256dh="A" * 40, auth="B" * 20
    )
    db_session.add(sub)
    await db_session.commit()
    assert await deliver_to_subs(db_session, [sub], "t", "b", "tag", "/inbox") == 0
    assert await _phones(db_session) == [_endpoint(1)]  # a hiccup, not a phone that is gone


@pytest.mark.parametrize(
    ("problem", "code", "words"),
    [
        (cloudinary.exceptions.BadRequest("Invalid image file"), 400, "damaged"),
        (cloudinary.exceptions.RateLimited("slow down"), 503, "Try again"),
    ],
)
async def test_a_picture_that_cannot_be_saved_says_why(
    api_client: AsyncClient, problem: Exception, code: int, words: str
) -> None:
    await _login(api_client)
    with patch(
        "app.services.media.attachments.upload_bytes_to_cloudinary", side_effect=problem
    ):
        r = await api_client.post(
            "/api/media/upload", files={"file": ("a.png", b"hello", "image/png")}
        )
    assert r.status_code == code and words in r.json()["detail"]
