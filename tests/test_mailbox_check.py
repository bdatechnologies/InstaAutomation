"""The mailbox check: a dropped connection or one bad email never costs the others."""

import imaplib
import logging
import time
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.routes import inbox_scheduled
from app.models.message import Message
from app.models.project import Project
from app.models.setting import ErrorLog
from app.services import chat_routing, email_inbox
from app.services import email_channel as mail
from app.services.email_channel import MailboxConfig
from app.workers import tasks
from tests.test_email_channel import _project, _raw


@pytest.fixture(autouse=True)
def _db(db_session: AsyncSession, fake_redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    factory = async_sessionmaker(bind=db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(tasks, "AsyncSessionLocal", factory)
    monkeypatch.setattr("app.core.redis.get_redis", lambda: fake_redis)


async def _two(db: AsyncSession) -> tuple[Project, Project]:
    first = await _project(db)
    first.email_address = "help@first.example.com"
    await db.commit()
    second = await _project(db)
    return first, second


def _batch(*nums: int) -> mail.FetchResult:
    return mail.FetchResult(
        7, max(nums), [(n, _raw(sender=f"c{n}@gmail.com", msg_id=f"<m{n}@x>")) for n in nums]
    )


async def _senders(db: AsyncSession) -> list[str]:
    return sorted((await db.scalars(select(Message.subscriber_id))).all())


async def test_a_dropped_connection_does_not_stop_the_other_mailboxes(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    await _two(db_session)

    async def fetch(cfg: mail.MailboxConfig, *_: int) -> mail.FetchResult:
        if fetch.calls == 0:  # type: ignore[attr-defined]
            fetch.calls = 1  # type: ignore[attr-defined]
            raise imaplib.IMAP4.abort("socket error: EOF")
        return _batch(1)

    fetch.calls = 0  # type: ignore[attr-defined]
    with patch.object(mail, "fetch_new", fetch), caplog.at_level(logging.ERROR):
        await tasks.check_mailboxes({})
    assert await _senders(db_session) == ["email:c1@gmail.com"]


async def test_one_bad_email_does_not_lose_the_next_ones(db_session: AsyncSession) -> None:
    await _project(db_session)
    real = email_inbox.import_email

    async def flaky(db: Any, project: Any, parsed: Any, bot_on: bool) -> bool:
        if parsed.from_email == "c2@gmail.com":
            await db.scalar(select(Message.id))  # like the real one: it is already at work
            raise RuntimeError("bad email")
        return await real(db, project, parsed, bot_on=bot_on)

    async def fetch(cfg: Any, last_uid: int, *_: int) -> mail.FetchResult:
        return _batch(1, 2, 3) if last_uid == 0 else mail.FetchResult(7, last_uid)

    with patch.object(mail, "fetch_new", fetch), patch.object(email_inbox, "import_email", flaky):
        for _ in range(3):
            try:
                await tasks.check_mailboxes({})
            except Exception as exc:  # noqa: BLE001
                print("CRASH", type(exc).__name__)
    assert await _senders(db_session) == ["email:c1@gmail.com", "email:c3@gmail.com"]
    lost = (await db_session.scalars(select(ErrorLog))).all()
    assert [(e.kind, e.ref) for e in lost] == [("email", "c2@gmail.com")]  # the team can see it


async def test_a_restart_halfway_reads_the_rest_later(db_session: AsyncSession) -> None:
    await _project(db_session)
    real, asked = email_inbox.import_email, []

    class Restart(BaseException):
        pass

    async def killed(db: Any, project: Any, parsed: Any, bot_on: bool) -> bool:
        if parsed.from_email == "c2@gmail.com" and len(asked) == 1:
            raise Restart
        return await real(db, project, parsed, bot_on=bot_on)

    async def fetch(cfg: Any, last_uid: int, *_: int) -> mail.FetchResult:
        asked.append(last_uid)
        todo = [n for n in (1, 2, 3) if n > last_uid]
        return _batch(*todo) if todo else mail.FetchResult(7, last_uid)

    with patch.object(mail, "fetch_new", fetch), patch.object(email_inbox, "import_email", killed):
        with pytest.raises(Restart):
            await tasks.check_mailboxes({})
        await tasks.check_mailboxes({})
        await tasks.check_mailboxes({})
    assert asked == [0, 1, 3]
    assert await _senders(db_session) == [f"email:c{n}@gmail.com" for n in (1, 2, 3)]


async def test_an_unreadable_email_is_named_once_and_passed(db_session: AsyncSession) -> None:
    p = await _project(db_session)

    async def fetch(cfg: Any, last_uid: int, *_: int) -> mail.FetchResult:
        return _batch(1) if last_uid == 0 else mail.FetchResult(7, last_uid)

    with patch.object(mail, "fetch_new", fetch), patch.object(
        mail, "parse_email", side_effect=ValueError("odd")
    ):
        await tasks.check_mailboxes({})
        await tasks.check_mailboxes({})
    await db_session.refresh(p)
    assert p.email_settings["last_uid"] == 1
    assert len((await db_session.scalars(select(ErrorLog))).all()) == 1


@pytest.mark.parametrize(("minutes", "shown"), [(1, "connected"), (30, "error")])
async def test_only_a_lasting_break_is_shown_as_a_problem(
    db_session: AsyncSession, minutes: int, shown: str
) -> None:
    p = await _project(db_session)
    worked = int(time.time() * 1000) - minutes * 60_000
    p.email_settings = {**p.email_settings, "checked_at_ms": worked}
    await db_session.commit()
    with patch.object(mail, "fetch_new", side_effect=mail.MailboxDropped("cut off")):
        await tasks.check_mailboxes({})
    await db_session.refresh(p)
    assert p.email_settings["status"] == shown


class FakeImap:
    """A mail server that hangs up after `works` answers."""

    def __init__(self, works: int) -> None:
        self.works = works

    def _answer(self) -> None:
        self.works -= 1
        if self.works < 0:
            raise imaplib.IMAP4.abort("socket error: EOF")

    def select(self, *_: Any, **__: Any) -> tuple[str, list[bytes]]:
        self._answer()
        return "OK", [b"3"]

    def status(self, _folder: str, item: str) -> tuple[str, list[bytes]]:
        self._answer()
        return "OK", [b"x (UIDVALIDITY 7)" if "VALIDITY" in item else b"x (UIDNEXT 4)"]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        self._answer()
        if command == "search":
            return "OK", [b"1 2 3"]
        return "OK", [b"1 (RFC822.SIZE 9)"] if "SIZE" in args[-1] else [(b"1", b"mail")]


@pytest.mark.parametrize("works", range(11))
def test_a_mail_server_may_hang_up_at_any_moment(works: int) -> None:
    cfg = MailboxConfig("a", "a", "p", "h", 993, "h", 465, "F")
    with patch.object(mail, "_imap_login", return_value=FakeImap(works)):
        if works < 6:  # before the first email was read
            with pytest.raises(mail.MailboxDropped):
                mail.fetch_new_sync(cfg, 0, 7)
        else:
            got = mail.fetch_new_sync(cfg, 0, 7)
            assert got.last_uid == len(got.raws) == (works - 4) // 2


async def test_a_failed_project_does_not_stop_chat_routing(db_session: AsyncSession) -> None:
    on = {"overdue_alert": True, "reply_target_min": 5}
    db_session.add_all([Project(name=n, ticket_settings=on) for n in ("One", "Two")])
    await db_session.commit()
    seen: list[str] = []

    async def route(db: AsyncSession, project: Project, _now: int) -> dict[str, int]:
        await db.scalar(select(Message.id))
        seen.append(project.name)
        if len(seen) == 1:
            raise RuntimeError("broken")
        return {"assigned": 0, "alerted": 1}

    with patch.object(chat_routing, "route_project", route):
        done = await chat_routing.run_chat_routing(db_session, 1)
    assert seen == ["One", "Two"] and done["alerted"] == 1


async def test_a_scheduled_reply_that_fails_is_marked_and_the_next_one_goes(
    db_session: AsyncSession,
) -> None:
    from app.models.scheduled_reply import ScheduledReply

    p = Project(name="Shop")
    db_session.add(p)
    await db_session.flush()
    for i in (1, 2):
        db_session.add(
            ScheduledReply(
                project_id=p.id, subscriber_id=f"web:{i}", text="hi", send_at_ms=i,
                created_at_ms=1, status=inbox_scheduled.SCHEDULED, author={"role": "admin"},
            )
        )
    await db_session.commit()

    async def send(sub: str, _b: Any, _r: Any, db: AsyncSession, *_: Any) -> None:
        await db.scalar(select(Message.id))
        if sub == "web:1":
            raise RuntimeError("broken")

    with patch("app.api.routes.inbox.send_manual_reply", send):
        assert await inbox_scheduled.send_due_replies(db_session, 10) == 1
    left = (await db_session.scalars(select(ScheduledReply))).all()
    assert [(r.subscriber_id, r.status) for r in left] == [("web:1", inbox_scheduled.FAILED)]
