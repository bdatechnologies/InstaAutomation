"""Run the project's bot on an inbound message and deliver its reply on the lead's channel."""

import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import acquire_dm_rate_slot, get_redis, publish_inbox_event
from app.models.knowledge import BotReplyLog
from app.models.lead import Lead
from app.models.message import Message
from app.models.project import Project
from app.models.setting import ErrorLog
from app.services import bot_limits
from app.services.alerts import record_send_failure
from app.services.bot.citations import cite, strip_citations
from app.services.bot.engine import BotReply, answer, is_greeting
from app.services.bot.ig_buttons import chips_for
from app.services.bot.misses import new_miss
from app.services.bot.turns import Turn
from app.services.bot.wording import asked_about, asks_nothing
from app.services.flow.engine import is_within_24h_window
from app.services.meta.client import MetaAPIError, send_dm
from app.services.photo_limits import bot_ask

BOT_PAUSE_MS = 24 * 60 * 60 * 1000
HISTORY_MESSAGES = 10
TURN = "_bot_turn"  # only on the object of the job that answers, never saved


async def _history(db: AsyncSession, project: Project, lead: Lead) -> list[dict[str, str]]:
    recent = (
        await db.scalars(
            select(Message)
            .where(Message.project_id == project.id, Message.subscriber_id == lead.subscriber_id)
            .order_by(Message.id.desc())
            .limit(HISTORY_MESSAGES)
        )
    ).all()
    return [{"role": m.role, "text": m.text or ""} for m in reversed(recent)]


def _reply_log(project: Project, lead: Lead, reply: BotReply, now_ms: int) -> BotReplyLog:
    qa_ids: list[int] = []
    doc_ids: list[int] = []
    for m in reply.used:
        if m.entry.kind == "qa":
            if m.entry.item_id not in qa_ids:
                qa_ids.append(m.entry.item_id)
        elif m.entry.doc_id is not None and m.entry.doc_id not in doc_ids:
            doc_ids.append(m.entry.doc_id)
    return BotReplyLog(
        project_id=project.id,
        kind=reply.kind,
        source=reply.source,
        qa_ids=qa_ids,
        doc_ids=doc_ids,
        channel=lead.channel,
        subscriber_id=lead.subscriber_id,
        created_at_ms=now_ms,
    )


async def deliver_bot_message(
    db: AsyncSession,
    project: Project,
    lead: Lead,
    text: str,
    now_ms: int,
    sources: list[dict[str, Any]] | None = None,
    *,
    limited: bool = True,
) -> bool:
    """Send `text` to the lead (Instagram, email, WhatsApp, or the website widget) and log it.
    `limited=False`: news about their ticket, which the limit on automatic emails never stops."""
    turn: Turn | None = getattr(lead, TURN, None)
    if turn is not None and lead.channel != "web":  # on the website it is saved, or it isn't
        await turn.sending()
    sent = await _deliver(db, project, lead, text, now_ms, sources, limited=limited)
    if turn is not None:
        await (turn.finish() if sent else turn.not_sent())
    return sent


async def _deliver(
    db: AsyncSession,
    project: Project,
    lead: Lead,
    text: str,
    now_ms: int,
    sources: list[dict[str, Any]] | None,
    *,
    limited: bool,
) -> bool:
    mid: str | None = None
    if lead.channel != "web":
        text = strip_citations(text)  # numbered sources only show in the website chat
    if lead.channel == "instagram":
        if not project.ig_token or not project.ig_user_id:
            return False
        if not await acquire_dm_rate_slot(
            project.id, bot_limits.limit(project, "instagram_hour")
        ):
            return False
        try:
            mid = await send_dm(
                project.ig_token,
                project.ig_user_id,
                lead.subscriber_id,
                text,
                quick_replies=chips_for(sources) or None,  # buttons become tappable chips
            )
        except MetaAPIError as exc:
            db.add(
                ErrorLog(
                    project_id=project.id,
                    kind="ai_dm",
                    ref=lead.subscriber_id,
                    detail=str(exc),
                    created_at_ms=now_ms,
                )
            )
            await db.commit()
            await record_send_failure(str(exc), project.name)
            return False
    elif lead.channel == "email":
        from app.services.email_channel import MailboxError
        from app.services.email_inbox import email_text, send_email_reply

        if limited and not await bot_limits.take_email(project, lead.email or lead.subscriber_id):
            await bot_limits.reached(db, project, lead, now_ms)
            return False
        try:
            mid = await send_email_reply(
                db, project, lead, email_text(text, sources), automated=True
            )
        except MailboxError:
            return False
    elif lead.channel == "whatsapp":
        from app.services import whatsapp as wa

        if limited and wa.paused(project):
            return False  # "Pause automatic replies"
        text = wa.shortened(text)
        try:
            mid = await wa.send_text(db, project, lead, text, now_ms)
        except wa.WhatsAppError as exc:
            db.add(
                ErrorLog(
                    project_id=project.id,
                    kind="whatsapp_send",
                    ref=lead.subscriber_id,
                    detail=str(exc)[:500],
                    created_at_ms=now_ms,
                )
            )
            lead.needs_human = True  # couldn't answer: a person should
            await db.commit()
            return False
    elif lead.channel == "telegram":
        from app.services import telegram as tg

        try:
            mid = await tg.send_text(project, lead, text)
        except tg.TelegramError as exc:
            db.add(
                ErrorLog(
                    project_id=project.id,
                    kind="telegram_send",
                    ref=lead.subscriber_id,
                    detail=str(exc)[:500],
                    created_at_ms=now_ms,
                )
            )
            lead.needs_human = True
            await db.commit()
            return False

    db.add(
        Message(
            project_id=project.id,
            subscriber_id=lead.subscriber_id,
            role="bot",
            text=text,
            mid=mid,
            attachments=list(sources or []),
            created_at_ms=now_ms,
        )
    )
    await db.commit()
    await publish_inbox_event(
        project.id,
        lead.subscriber_id,
        "message.created",
        {
            "role": "bot",
            "text": text,
            "mid": mid,
            "created_at_ms": now_ms,
            "sources": sources or [],
        },
    )
    return True


async def person_owes_reply(db: AsyncSession, project: Project, lead: Lead) -> None:
    """The bot won't answer this message (a channel's bot is off, or a teammate took over), so mark
    the chat "Needs reply": otherwise the customer waits with nothing flagging it."""
    if lead.needs_human:
        return
    lead.needs_human = True
    await db.commit()
    await publish_inbox_event(project.id, lead.subscriber_id, "lead.updated", {"needs_human": True})


def _handled_key(project_id: int, mid: str) -> str:
    return f"instaflow:{project_id}:handled:{mid}"


async def handled(project_id: int, mid: str) -> None:
    """Everything that had to happen with this message has happened."""
    await get_redis().set(_handled_key(project_id, mid), "1", ex=2 * 86_400)


async def flag_if_unanswered(db: AsyncSession, project: Project, mid: str) -> None:
    """A message arrived again. Saved the first time, but was it answered too? The server may
    have stopped in between: then a person has to, as nothing else would ever look at it."""
    message = await db.scalar(
        select(Message).where(Message.project_id == project.id, Message.mid == mid)
    )
    if (
        message is None
        or message.role != "lead"
        or message.created_at_ms < time.time() * 1000 - BOT_PAUSE_MS
        or await get_redis().exists(_handled_key(project.id, mid))
    ):
        return
    chat = (Message.project_id == project.id, Message.subscriber_id == message.subscriber_id)
    answered = await db.scalar(
        select(Message.id).where(*chat, Message.id > message.id, Message.role != "lead").limit(1)
    )
    lead = await db.scalar(
        select(Lead).where(
            Lead.project_id == project.id, Lead.subscriber_id == message.subscriber_id
        )
    )
    if answered is None and lead is not None and lead.status != "blocked":
        await person_owes_reply(db, project, lead)


async def _still_ours(db: AsyncSession, project: Project, lead: Lead) -> bool:
    """Finding the answer takes seconds. A teammate who replied, paused or blocked the chat
    meanwhile has the last word."""
    try:
        await db.refresh(lead)
    except InvalidRequestError:
        return False  # the chat was deleted
    if lead.status == "paused":
        await person_owes_reply(db, project, lead)
    return lead.status == "active" and not lead.bot_paused_at


async def _answer_each(
    db: AsyncSession,
    project: Project,
    questions: list[str],
    signed_in: bool,
    together: BotReply | None,
) -> tuple[BotReply | None, list[str]]:
    """Several questions sent together: the saved answer of each one, and the ones without any.
    `together`: the saved answer that fits all of them read as one, which may be just one of them."""
    found: list[BotReply] = []
    open_: list[str] = []
    for question in questions:
        said = [{"role": "lead", "text": question}]
        reply = await answer(db, project, said, question, signed_in=signed_in, use_ai=False)
        if reply is not None and reply.kind == "answer":
            if all(reply.text != f.text for f in found):
                found.append(reply)
        elif reply is not None and reply.kind == "handoff" and not asks_nothing(question):
            # "in the Surat shop" or "where is it?" only says more about the question beside it.
            if together is None or ("?" in question and asked_about(question)):
                open_.append(question)
    if together is not None and all(together.text != f.text for f in found):
        found.append(together)
    if not found:
        return None, open_
    first = found[0]
    used = [m for f in found for m in f.used]
    text = "\n\n".join(f.text for f in found)
    return BotReply("answer", text, first.score, first.source, first.matches, used), open_


async def run_bot(
    db: AsyncSession,
    project: Project,
    lead: Lead,
    text: str,
    now_ms: int,
    questions: list[str] | None = None,
) -> None:
    """Answer an inbound message that no keyword flow handled.

    `project.ai_chatbot` only decides whether AI helps: what the Knowledge holds is always
    answered. A chat is silenced in the Inbox.
    `questions`: messages sent right after each other, answered together. `text` is all of them.
    """
    # Checked here too: someone may pause the bot while the question is on its way.
    if lead.status != "active":
        if lead.status == "paused":
            await person_owes_reply(db, project, lead)
        return
    from app.services.bot.ticket_flow import ticket_request, ticket_status_reply
    from app.services.bot.ticket_words import asks_for_ticket, only_asks_for_ticket

    # A human replied recently: stay out of their conversation for 24h. Except for a plain
    # "raise a ticket": the teammate may be gone by now, and the form needs nobody.
    if lead.bot_paused_at and lead.channel == "web" and only_asks_for_ticket(text):
        if await bot_limits.take(project, lead, midway=True):
            await ticket_request(db, project, lead, text, now_ms)
        else:
            await person_owes_reply(db, project, lead)
        return
    if lead.bot_paused_at:
        if now_ms - lead.bot_paused_at < BOT_PAUSE_MS:
            await person_owes_reply(db, project, lead)
            return
        lead.bot_paused_at = None
        await db.commit()
    if lead.channel == "instagram" and (
        not project.ig_connected or not is_within_24h_window(lead, now_ms)
    ):
        return
    if lead.channel == "email" and not (project.email_settings or {}).get("bot_enabled"):
        await person_owes_reply(db, project, lead)
        return
    if lead.channel == "whatsapp":
        from app.services import whatsapp as wa

        if not wa.bot_enabled(project):
            await person_owes_reply(db, project, lead)
            return
    if lead.channel == "telegram":
        from app.services import telegram as tg

        if not tg.bot_enabled(project):
            await person_owes_reply(db, project, lead)
            return

    # Someone who asks for a ticket gets it a while longer.
    wants_ticket = lead.channel in ("web", "instagram") and asks_for_ticket(text)
    if not await bot_limits.take(project, lead, midway=wants_ticket):
        await bot_limits.reached(db, project, lead, now_ms)
        return
    if await ticket_request(db, project, lead, text, now_ms):
        return
    # "Where is my ticket?" / "TKT-10042": answered from the database, instantly.
    status_text = await ticket_status_reply(db, project, lead, text, now_ms)
    if status_text:
        if not await deliver_bot_message(db, project, lead, status_text, now_ms):
            await person_owes_reply(db, project, lead)
        return

    # Only a website visitor the site vouched for (verified) gets signed-in-only articles.
    verified = lead.channel == "web" and bool(lead.identity_verified)
    parts = [q for q in questions or [] if not is_greeting(q)]
    if len(questions or []) > 1 and parts:
        text = "\n".join(parts)  # "Hi" before the question only makes it harder to find
    reply = await answer(db, project, await _history(db, project, lead), text, signed_in=verified)
    unanswered: list[str] = []
    no_answer = reply is None or reply.kind == "handoff"
    if len(parts) > 1 and (no_answer or (reply and reply.source == "qa")):
        together = None if no_answer else reply
        each, unanswered = await _answer_each(db, project, parts, verified, together)
        reply = each or reply
    if not await _still_ours(db, project, lead):
        return
    if reply is None:
        if not text.strip():
            return
        # Nothing to answer from: no knowledge yet, and Gemini is off, down or out of its free
        # limit. A person has to, or the customer would wait with nobody knowing.
        if lead.channel != "web":
            await person_owes_reply(db, project, lead)
            return
        reply = BotReply("handoff", project.handoff_message, 0.0, "handoff")
    if reply.kind != "greeting":
        db.add(_reply_log(project, lead, reply, now_ms))
        await db.commit()
    if reply.kind == "handoff":
        from app.services.bot.ticket_flow import handoff_reply

        db.add(await new_miss(db, project.id, text, reply.score, lead.channel, now_ms))
        already_handed_off = lead.needs_human
        lead.needs_human = True
        await db.commit()
        # Team live: hand over to live chat. Away (website): offer to raise a ticket.
        handoff_text, buttons = await handoff_reply(
            db, project, lead, now_ms, already_handed_off
        )
        if handoff_text:
            buttons = [*await bot_ask(project, lead, text), *buttons]
            await deliver_bot_message(db, project, lead, handoff_text, now_ms, sources=buttons)
        # The website chat may now offer to send the reply by email too.
        await publish_inbox_event(
            project.id, lead.subscriber_id, "lead.updated", {"needs_human": True}
        )
        return
    reply_text, sources = await cite(db, reply)
    if reply.kind == "answer" and lead.channel in ("web", "instagram"):
        sources = [*sources, {"type": "actions", "kind": "solved"}]  # "Did this solve it?"
    sources = [*await bot_ask(project, lead, text), *sources]
    if not await deliver_bot_message(db, project, lead, reply_text, now_ms, sources=sources):
        await person_owes_reply(db, project, lead)  # it didn't go out: they still wait
    if unanswered and reply.kind == "answer":
        for question in unanswered:
            db.add(await new_miss(db, project.id, question, 0.0, lead.channel, now_ms))
        await db.commit()
        await person_owes_reply(db, project, lead)
