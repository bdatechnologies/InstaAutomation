"""Signing in under attack: many tries at the same moment, and locked people getting back in."""

import asyncio
import threading
from collections import Counter

import fakeredis.aioredis
import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import _save_new_hash
from app.core import security
from app.core.config import get_settings
from app.core.security import create_password_link_token, hash_password
from app.models.team import TeamUser
from app.services import login_limits

PASSWORD = "secret-password"
LOGIN = "/api/auth/login"


async def _person(db: AsyncSession, name: str = "priya") -> TeamUser:
    user = TeamUser(username=name, display_name=name, password_hash=hash_password(PASSWORD))
    db.add(user)
    await db.commit()
    return user


async def _login(client: AsyncClient, name: str, password: str = PASSWORD) -> int:
    client.cookies.clear()
    return (await client.post(LOGIN, json={"username": name, "password": password})).status_code


async def test_guesses_at_the_same_moment_count_one_by_one(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    async def guess() -> str:
        await login_limits.check_lockout("priya", "1.2.3.4")  # all of them get past this one
        await asyncio.sleep(0.05)
        try:
            await login_limits.record_failure("Priya", "1.2.3.4")
        except HTTPException as exc:
            return str(exc.status_code)
        return "wrong"

    assert Counter(await asyncio.gather(*[guess() for _ in range(40)])) == {"wrong": 5, "429": 35}
    with pytest.raises(HTTPException):  # also for the right password, checked after them
        await login_limits.check_lockout("priya", "1.2.3.4")
    # One machine's flood doesn't use up the tries that lock the account for everyone.
    assert await fake_redis.get("instaflow:login-fail:user:priya") == "5"
    await login_limits.check_lockout("priya", "5.6.7.8")


async def test_a_new_password_ends_the_wait(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    user = await _person(db_session)
    other = await _person(db_session, "priya2")
    for name in ("priya", "priya2"):
        for _ in range(5):
            assert await _login(api_client, name, "wrong-one") == 401
        assert await _login(api_client, name) == 429
    token = create_password_link_token(user.id, user.password_hash, "reset")
    r = await api_client.post(
        "/api/auth/set-password", json={"token": token, "new_password": "brand-new-1"}
    )
    assert r.status_code == 200
    assert await _login(api_client, "priya", "brand-new-1") == 200
    assert await _login(api_client, "priya2") == 429  # someone else's wait goes on
    # An admin giving a new password helps too.
    s = get_settings()
    assert await _login(api_client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD) == 200
    r = await api_client.patch(f"/api/team/{other.id}", json={"password": "from-admin-1"})
    assert r.status_code == 200
    assert await _login(api_client, "priya2", "from-admin-1") == 200


async def test_forgive_takes_odd_names_literally(
    fake_redis: fakeredis.aioredis.FakeRedis,
) -> None:
    for name in ("a*", "ab", "[x]"):
        await login_limits.record_failure(name, "1.1.1.1")
    await login_limits.forgive("a*")
    await login_limits.forgive("[X]")
    assert [k async for k in fake_redis.scan_iter("*user-ip*")] == [
        "instaflow:login-fail:user-ip:ab:1.1.1.1"
    ]


async def test_a_password_is_replaced_only_once(db_session: AsyncSession) -> None:
    user = await _person(db_session)
    old = user.password_hash
    assert await _save_new_hash(db_session, user, old, "first")
    assert not await _save_new_hash(db_session, user, old, "second")
    await db_session.refresh(user)
    assert user.password_hash == "first"


async def test_capitals_in_the_username_dont_matter(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _person(db_session)
    assert await _login(api_client, "Priya") == 200
    me = (await api_client.get("/api/auth/me")).json()
    assert me["username"] == "priya"
    s = get_settings()
    assert await _login(api_client, s.ADMIN_USERNAME.upper(), s.ADMIN_PASSWORD) == 200
    assert (await api_client.get("/api/auth/me")).json()["username"] == s.ADMIN_USERNAME


async def test_every_wrong_name_takes_one_check_off_the_main_thread(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _person(db_session)
    s = get_settings()
    assert await _login(api_client, s.ADMIN_USERNAME, s.ADMIN_PASSWORD) == 200
    seen: list[str] = []
    real = security.verify_password

    def watched(plain: str, stored: str) -> bool:
        seen.append(threading.current_thread().name)
        return real(plain, stored)

    monkeypatch.setattr(security, "verify_password", watched)
    for name in (s.ADMIN_USERNAME, "priya", "nobody"):
        seen.clear()
        assert await _login(api_client, name, "wrong-one") == 401
        assert len(seen) == 1 and seen[0].startswith("password"), name
