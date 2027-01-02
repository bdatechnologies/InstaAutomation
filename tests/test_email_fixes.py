"""Emails: nothing the customer wrote or attached disappears without a word."""

import asyncio
from email.message import EmailMessage
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.services import email_channel as mail
from app.services import email_inbox
from app.workers import tasks
from tests.test_email_channel import SUPPORT, _project, _raw

WROTE = "On Mon, 7 Dec 2026 at 10:00, Shop <s@shop.com> wrote:"


def _text(body: str, **headers: str) -> str:
    parsed = mail.parse_email(_raw(body=body, **headers))
    assert parsed is not None
    return parsed.text


def _mime(*parts: Any, sub: str = "mixed") -> bytes:
    m = MIMEMultipart(sub)
    m["From"], m["To"] = "Asha <asha@gmail.com>", SUPPORT
    m["Subject"], m["Message-ID"] = "Broken", "<x1@x>"
    for part in parts:
        m.attach(part)
    return bytes(m)


def _photo(name: str, how: str = "attachment") -> MIMEImage:
    part = MIMEImage(b"\xff\xd8\xff\xe0" + b"x" * 60_000, "jpeg")
    part.add_header("Content-Disposition", how, filename=name)
    return part


# --- What they wrote ---


def test_a_forwarded_email_is_kept() -> None:
    forwarded = (
        "---------- Forwarded message ---------\nFrom: Bank <b@bank.com>\n"
        "Date: Mon, 7 Dec 2026 at 10:00\nSubject: Refund\n\nRefund 4521 was rejected."
    )
    assert "Refund 4521 was rejected." in _text(forwarded)
    said = _text(f"Please help with this\n\n{forwarded}")
    assert said.startswith("Please help with this") and "Refund 4521 was rejected." in said
    outlook = "See below\n\nFrom: Bank <b@bank.com>\nSent: Monday\nTo: a\n\nRefund rejected"
    assert "Refund rejected" in _text(outlook, subject="Fwd: Refund")


def test_answers_between_the_quoted_lines_are_kept() -> None:
    said = _text(
        f"Answers below.\n\n{WROTE}\n> What is your order number?\nIt is 4521\n"
        "> Which address?\n12 Park Street",
        In_Reply_To="<a@b>",
    )
    assert [ln for ln in said.split("\n") if ln] == [
        "Answers below.", "It is 4521", "12 Park Street",
    ]
    assert _text(f"{WROTE}\n> Order number?\n\nIt is 4521", In_Reply_To="<a@b>") == "It is 4521"


def test_a_sentence_that_only_looks_like_a_quote_is_kept() -> None:
    body = "Problem with my order\nOn the box somebody wrote:\nFRAGILE\nand it was broken. Refund me please."
    assert "Refund me please." in _text(body)


@pytest.mark.parametrize("below", [
    f"{WROTE}\n> old text\n> more",
    f"{WROTE}\n\nold text",
    "-----Original Message-----\nFrom: Shop\n\nold text",
    f"{WROTE}\n> ---------- Forwarded message ---------\n> old text",
    f"{WROTE}\n\n---------- Forwarded message ---------\nold text",
])
def test_the_earlier_emails_of_a_reply_are_still_left_out(below: str) -> None:
    assert _text(f"Thanks, it works\n\n{below}", In_Reply_To="<a@b>") == "Thanks, it works"


def test_text_after_a_photo_is_kept() -> None:
    """An iPhone sends text, photo, text as three parts."""
    parsed = mail.parse_email(
        _mime(MIMEText("This is the box:"), _photo("a.jpg", "inline"), MIMEText("Order 4521."))
    )
    assert parsed is not None
    assert "This is the box:" in parsed.text and "Order 4521." in parsed.text
    assert [a[0] for a in parsed.attachments] == ["a.jpg"]


def test_a_photo_inside_the_formatted_copy_is_kept() -> None:
    """Apple Mail: plain text, or formatted text together with its photo."""
    rich = MIMEMultipart("related")
    rich.attach(MIMEText("<p>see photo</p>", "html"))
    rich.attach(_photo("a.jpg", "inline"))
    parsed = mail.parse_email(_mime(MIMEText("see photo"), rich, sub="alternative"))
    assert parsed is not None
    assert parsed.text == "see photo"
    assert [a[0] for a in parsed.attachments] == ["a.jpg"]


async def test_files_that_do_not_fit_are_named(db_session: AsyncSession, fake_redis: Any) -> None:
    p = await _project(db_session)
    big = MIMEApplication(b"%PDF" + b"1" * (mail.MAX_ATTACHMENT_BYTES + 5), "pdf")
    big.add_header("Content-Disposition", "attachment", filename="contract.pdf")
    raw = _mime(MIMEText("photos"), big, *[_photo(f"p{n}.jpg") for n in range(7)])
    upload = AsyncMock(return_value={"secure_url": "https://x/y.jpg", "public_id": "y"})
    with patch.object(email_inbox, "upload_bytes_to_cloudinary", upload):
        await email_inbox._import_raw(db_session, p, raw, bot_on=False)
    text = await db_session.scalar(select(Message.text))
    for name in ("contract.pdf (too big)", "p5.jpg", "p6.jpg"):
        assert name in (text or "")


async def test_a_photo_that_could_not_be_saved_asks_for_a_person(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p = await _project(db_session, bot=True)
    with (
        patch.object(
            email_inbox, "upload_bytes_to_cloudinary", AsyncMock(side_effect=RuntimeError("down"))
        ),
        patch("app.services.bot.respond.run_bot", AsyncMock()),
    ):
        await email_inbox._import_raw(db_session, p, _mime(_photo("a.jpg")), bot_on=True)
    lead = await db_session.scalar(select(Lead))
    assert lead is not None and lead.needs_human
    assert "a.jpg" in (await db_session.scalar(select(Message.text)) or "")


async def test_a_very_long_email_says_it_was_cut(db_session: AsyncSession, fake_redis: Any) -> None:
    p = await _project(db_session)
    await email_inbox._import_raw(db_session, p, _raw(body="word " * 3000), bot_on=False)
    assert "This email is longer" in (await db_session.scalar(select(Message.text)) or "")


# --- The mailbox ---


class Imap:
    """A mailbox with emails 1-11. `broken` are the numbers it refuses to give."""

    def __init__(self, broken: tuple[int, ...] = (), busy: bool = False, status: bool = True):
        self.broken, self.busy, self.status_ok = broken, busy, status

    def select(self, *_a: Any, **_k: Any) -> Any:
        return "OK", [b"3"]

    def status(self, _folder: str, item: str) -> Any:
        if not self.status_ok:
            return "NO", [b"[UNAVAILABLE] try later"]
        return "OK", [f'"HelpAssist" ({item.strip("()")} {7 if "VALID" in item else 12})'.encode()]

    def uid(self, cmd: str, *a: Any) -> Any:
        if cmd == "search":
            low = int(a[0].split()[1].split(":")[0])
            return "OK", [" ".join(str(n) for n in range(max(1, low), 12)).encode()]
        if self.busy:
            return "NO", [b"[THROTTLED] slow down"]
        if "SIZE" in a[1]:
            return "OK", [b"1 (UID 11 RFC822.SIZE 500)"]
        raw = _raw(msg_id=f"<u{a[0]}@x>")
        if "HEADER" in a[1]:
            return "OK", [(b"1 (BODY[HEADER] {5}", raw.split(b"\n\n")[0] + b"\n\n"), b")"]
        if int(a[0]) in self.broken:
            return "NO", [b"can't open this one"]
        return "OK", [(b"1 (BODY[] {5}", raw), b")"]

    def logout(self) -> None: ...


async def _mailbox(db: AsyncSession) -> Project:
    p = await _project(db)
    p.email_settings = {**p.email_settings, "last_uid": 10, "uidvalidity": 7}
    await db.commit()
    return p


async def test_a_busy_mail_server_loses_nothing(db_session: AsyncSession, fake_redis: Any) -> None:
    p = await _mailbox(db_session)
    with patch.object(mail, "_imap_login", lambda _c: Imap(busy=True)):
        await email_inbox.check_mailbox(db_session, p)
    assert p.email_settings["last_uid"] == 10
    with patch.object(mail, "_imap_login", lambda _c: Imap()):
        assert await email_inbox.check_mailbox(db_session, p) == 1


async def test_a_busy_folder_does_not_bring_old_emails_back(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p = await _mailbox(db_session)
    with patch.object(mail, "_imap_login", lambda _c: Imap(status=False)):
        await email_inbox.check_mailbox(db_session, p)
    assert (p.email_settings["last_uid"], p.email_settings["uidvalidity"]) == (10, 7)
    with patch.object(mail, "_imap_login", lambda _c: Imap()):
        assert await email_inbox.check_mailbox(db_session, p) == 1


async def test_one_email_that_cannot_be_opened_is_still_shown(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p = await _mailbox(db_session)
    with patch.object(mail, "_imap_login", lambda _c: Imap(broken=(11,))):
        assert await email_inbox.check_mailbox(db_session, p) == 1
    assert "mailbox" in (await db_session.scalar(select(Message.text)) or "")


async def test_a_restart_while_answering_leaves_it_to_a_person(
    db_session: AsyncSession, fake_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        tasks, "AsyncSessionLocal",
        async_sessionmaker(bind=db_session.bind, class_=AsyncSession, expire_on_commit=False),
    )
    await _project(db_session, bot=True)

    async def fetch(_cfg: Any, last: int, *_a: Any) -> mail.FetchResult:
        return mail.FetchResult(7, 5, [(5, _raw())]) if last < 5 else mail.FetchResult(7, last)

    answering = asyncio.Event()

    async def slow(*_a: Any) -> None:
        answering.set()
        await asyncio.sleep(30)

    with patch.object(mail, "fetch_new", fetch), patch("app.services.bot.respond.run_bot", slow):
        job = asyncio.create_task(tasks.check_mailboxes({}))
        await asyncio.wait_for(answering.wait(), 5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await tasks.check_mailboxes({})
    db_session.expire_all()
    assert await db_session.scalar(select(Lead.needs_human))


# --- Website forms: sent by the site, "Reply-To" is the visitor ---


def _form(msg_id: str = "<f1@x>", sender: str = "Shop <web@shop-site.com>", **more: str) -> bytes:
    return _raw(
        sender=sender, Reply_To="Ravi <ravi@gmail.com>", msg_id=msg_id, subject="New enquiry",
        body="I want 50 units", **more,
    )


async def test_a_form_is_answered_to_the_visitor(db_session: AsyncSession, fake_redis: Any) -> None:
    p = await _project(db_session, bot=True)
    known = Lead(
        project_id=p.id, subscriber_id="email:ravi@gmail.com", channel="email",
        email="ravi@gmail.com", identity_verified=True,
    )
    db_session.add(known)
    await db_session.commit()
    bot = AsyncMock()
    with patch("app.services.bot.respond.run_bot", bot):
        await email_inbox._import_raw(db_session, p, _form(), bot_on=True)
    bot.assert_not_awaited()
    message = await db_session.scalar(select(Message))
    assert message is not None and "web@shop-site.com" in (message.text or "")
    assert message.subscriber_id != known.subscriber_id  # anyone can type Ravi's address
    lead = await db_session.scalar(
        select(Lead).where(Lead.subscriber_id == message.subscriber_id)
    )
    assert lead is not None and lead.needs_human and not lead.identity_verified
    sent: list[EmailMessage] = []

    async def send(_cfg: Any, m: EmailMessage) -> None:
        sent.append(m)

    with patch.object(mail, "send", send):
        mid = await email_inbox.send_email_reply(db_session, p, lead, "Sure!", automated=False)
    assert "ravi@gmail.com" in str(sent[0]["To"])
    db_session.add(
        Message(project_id=p.id, subscriber_id=lead.subscriber_id, role="agent", text="Sure!",
                mid=mid, created_at_ms=1)
    )
    await db_session.commit()
    # Ravi answers from that address: the talk goes on in the same chat.
    reply = _raw(
        sender="Ravi <ravi@gmail.com>", msg_id="<r1@x>", In_Reply_To=str(sent[0]["Message-ID"]),
        subject="Re: New enquiry", body="Great, thanks",
    )
    with patch("app.services.bot.respond.run_bot", bot):
        await email_inbox._import_raw(db_session, p, reply, bot_on=True)
    last = await db_session.scalar(select(Message).order_by(Message.id.desc()).limit(1))
    assert last is not None
    assert (last.subscriber_id, last.role) == (lead.subscriber_id, "lead")


async def test_a_form_the_site_sends_from_the_support_address_comes_in(
    db_session: AsyncSession, fake_redis: Any
) -> None:
    p = await _project(db_session)
    assert await email_inbox._import_raw(
        db_session, p, _form(sender=f"Shop <{SUPPORT}>"), bot_on=False
    )
    assert not await email_inbox._import_raw(  # our own reply, copied into the folder
        db_session, p, _raw(sender=f"Shop <{SUPPORT}>", msg_id="<o@x>"), bot_on=False
    )


def test_a_newsletter_or_a_reply_is_no_form() -> None:
    for more in ({"List_Id": "<news.x.com>"}, {"In_Reply_To": "<a@b>"}):
        parsed = mail.parse_email(_form(**more))
        assert parsed is not None and not parsed.form_reply_to
