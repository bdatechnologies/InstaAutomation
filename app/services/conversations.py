"""Conversation status (Open / Snoozed / Closed), shared by the inbox, webhooks and widget.

Like Intercom: a conversation is Open until someone closes or snoozes it. A new message from
the contact reopens it, and a snooze ends on its own when its time is up.
"""

import uuid
from typing import Any

from sqlalchemy import case, delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.live import tell_after_commit
from app.core.redis import publish_inbox_event
from app.models.lead import Lead, LeadTag
from app.models.message import Message
from app.models.notification import Notification

OPEN = "open"
SNOOZED = "snoozed"
CLOSED = "closed"
STATUSES = (OPEN, SNOOZED, CLOSED)

# Lead.status values: "active" and "paused" control the bot and flows; "blocked" also hides
# the contact from Open and keeps new messages from reopening the conversation.
BLOCKED = "blocked"


def apply_status(lead: Lead, status: str, now_ms: int, snoozed_until: int | None = None) -> None:
    """Change a conversation's status in the session (the caller commits)."""
    if lead.conversation_status == CLOSED and status != CLOSED and lead.closed_at:
        lead.last_closed_at_ms = lead.closed_at
    lead.conversation_status = status
    lead.snoozed_until = snoozed_until if status == SNOOZED else None
    lead.closed_at = now_ms if status == CLOSED else None
    if status == CLOSED:
        lead.needs_human = False
        # The next conversation starts fresh: chatbot rules may fire again.
        if (lead.metadata_json or {}).get("rules_fired"):
            lead.metadata_json = {
                k: v for k, v in (lead.metadata_json or {}).items() if k != "rules_fired"
            }


class ContactGone(Exception):
    """Someone deleted the contact a moment ago."""


async def lock_lead(db: AsyncSession, lead: Lead) -> None:
    """Reload the contact and lock its row until the next commit.

    Several things update a contact's details (metadata_json) at once: a chatbot rule adding a
    note while the Inbox marks the chat as seen. Without the lock the later write would put back
    an older copy and erase the other one's change. Pending changes are flushed first, so
    nothing the caller already set is lost. (SQLite, used in tests, ignores the lock.)

    `key_share`: the full lock also waits for everyone who has just added a message to this chat
    and not saved it yet. Two teammates replying at once then waited for each other, and one of
    the two replies failed (after an email had already gone out).
    """
    await db.flush()
    try:
        await db.refresh(lead, with_for_update={"key_share": True})
    except InvalidRequestError as exc:
        raise ContactGone from exc


# What teammates write in a chat is never dropped to make room; there can be this many notes.
MAX_NOTES = 500
# Lines the app adds itself ("Assigned to …", rules, automations): only the newest are kept.
MAX_AUTO_NOTES = 100


def _by_the_app(note: dict[str, Any]) -> bool:
    author = str(note.get("author") or "")
    return note.get("kind") == "system" or author.startswith(("Rule · ", "Automation · "))


def written_notes(notes: list[dict[str, Any]]) -> int:
    """How many of a chat's notes were written by a person."""
    return sum(not _by_the_app(n) for n in notes)


def keep_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A chat's notes (newest first) without the oldest lines the app added itself."""
    kept, lines = [], 0
    for note in notes:
        if _by_the_app(note):
            lines += 1
            if lines > MAX_AUTO_NOTES:
                continue
        kept.append(note)
    return kept


def whole_chat(lead: Lead) -> list[str]:
    """This chat and the chats merged into it: their messages show as one conversation."""
    merged = (lead.metadata_json or {}).get("merged_from") or []
    return [lead.subscriber_id, *(s for s in merged if isinstance(s, str))]


async def give_tag(db: AsyncSession, project_id: int, subscriber_id: str, tag: str) -> None:
    """Tag a contact (the caller commits). Two people adding the same tag at once is fine."""
    row = {"project_id": project_id, "subscriber_id": subscriber_id, "tag": tag}
    await db.execute(pg_insert(LeadTag).values(row).on_conflict_do_nothing())


async def add_contact(db: AsyncSession, lead: Lead) -> tuple[Lead, bool]:
    """Save a new contact. Returns it, and whether it really was new.

    Someone's first two messages can be handled at the same moment: both find no contact and
    both add one. The second then gets the first one's, instead of failing and losing its message.
    """
    project_id, subscriber_id = lead.project_id, lead.subscriber_id
    try:
        async with db.begin_nested():
            db.add(lead)
        return lead, True
    except IntegrityError:
        found = await db.scalar(
            select(Lead).where(Lead.project_id == project_id, Lead.subscriber_id == subscriber_id)
        )
        if found is None:
            raise
        return found, False


async def already_saved(db: AsyncSession, project_id: int, mid: str | None) -> bool:
    """Whether this message is in the chat. Certain only while its contact is locked: the same
    message delivered twice at once is otherwise missed by both."""
    if not mid:
        return False
    found = await db.scalar(
        select(Message.id).where(Message.project_id == project_id, Message.mid == mid)
    )
    return found is not None


async def mark_receipt(
    db: AsyncSession, project_id: int, lead: Lead, at: int, *, seen: bool
) -> bool:
    """Our replies up to `at` reached the contact (and were read, if `seen`).

    Moves the chat's `visitor_delivered_at_ms` / `visitor_seen_at_ms` forward only, commits,
    and tells the Inbox so the ticks update live. Returns True if a mark moved.
    """
    if at <= 0:
        return False
    await lock_lead(db, lead)
    meta = dict(lead.metadata_json or {})
    keys = ["visitor_delivered_at_ms"] + (["visitor_seen_at_ms"] if seen else [])
    moved = [k for k in keys if at > int(meta.get(k) or 0)]
    if not moved:
        return False
    for k in moved:
        meta[k] = at
    lead.metadata_json = meta
    await db.commit()
    for k in moved:
        kind = "visitor.seen" if k == "visitor_seen_at_ms" else "visitor.delivered"
        await publish_inbox_event(project_id, lead.subscriber_id, kind, {"at_ms": at})
    return True


async def publish_status(lead: Lead) -> None:
    """Tell open dashboards and the visitor's widget about the new status."""
    await publish_inbox_event(
        lead.project_id,
        lead.subscriber_id,
        "conversation.status",
        {"status": lead.conversation_status, "snoozed_until": lead.snoozed_until},
    )


def reopen_on_message(lead: Lead, now_ms: int) -> bool:
    """A new message from the contact brings a snoozed or closed conversation back to Open."""
    if lead.conversation_status == OPEN or lead.status == BLOCKED:
        return False
    apply_status(lead, OPEN, now_ms)
    return True


async def wake_snoozed(db: AsyncSession, now_ms: int) -> int:
    """Reopen conversations whose snooze has ended. Returns how many."""
    due = list(
        (
            await db.scalars(
                select(Lead).where(
                    Lead.conversation_status == SNOOZED,
                    Lead.snoozed_until.is_not(None),
                    Lead.snoozed_until <= now_ms,
                )
            )
        ).all()
    )
    for lead in due:
        apply_status(lead, OPEN, now_ms)
    await db.commit()
    for lead in due:
        await publish_status(lead)
    return len(due)


async def _forget_person(db: AsyncSession, project_id: int, lead: Lead) -> None:
    """Take a person out of the records that have to stay, so nothing leads back to them.

    The rows are kept on purpose: without its row a short link they were sent stops working, an
    Instagram comment counts as new (and the bot writes to them again), and reports lose numbers.
    """
    from app.models.comment import CommentEvent
    from app.models.flow import Flow, FlowSend
    from app.models.knowledge import BotReplyLog
    from app.models.link import LinkClick, TrackedLink

    sid = lead.subscriber_id
    nobody = f"deleted:{uuid.uuid4().hex}"
    codes = list(
        (
            await db.scalars(
                select(TrackedLink.code).where(
                    TrackedLink.project_id == project_id, TrackedLink.subscriber_id == sid
                )
            )
        ).all()
    )
    if codes:  # clicks can only be there with a link
        await db.execute(
            update(LinkClick)
            .where(LinkClick.code.in_(codes))
            .values(subscriber_id=nobody, user_agent=None)
        )
        await db.execute(
            update(TrackedLink).where(TrackedLink.code.in_(codes)).values(subscriber_id=nobody)
        )
    if lead.channel == "instagram":
        await db.execute(
            update(CommentEvent)
            .where(CommentEvent.project_id == project_id, CommentEvent.subscriber_id == sid)
            .values(
                subscriber_id=nobody,
                username=None,
                text="",
                error=None,
                # One still waiting for its turn must not be answered any more.
                status=case(
                    (CommentEvent.status == "queued", "ignored"), else_=CommentEvent.status
                ),
            )
        )
    await db.execute(
        update(FlowSend)
        .where(
            FlowSend.subscriber_id == sid,
            FlowSend.flow_id.in_(select(Flow.id).where(Flow.project_id == project_id)),
        )
        .values(subscriber_id=nobody, mid=None)
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        update(BotReplyLog)
        .where(BotReplyLog.project_id == project_id, BotReplyLog.subscriber_id == sid)
        .values(subscriber_id=nobody)
    )


async def _unmerge(db: AsyncSession, project_id: int, lead: Lead) -> None:
    """This chat goes away: no other chat may still say it is merged with it."""
    meta = lead.metadata_json or {}
    others = [*(meta.get("merged_from") or []), meta.get("merged_into")]
    for other in (
        await db.scalars(
            select(Lead).where(
                Lead.project_id == project_id,
                Lead.subscriber_id.in_([s for s in others if isinstance(s, str)]),
            )
        )
    ).all():
        kept = dict(other.metadata_json or {})
        if kept.get("merged_into") == lead.subscriber_id:
            kept.pop("merged_into")
        if lead.subscriber_id in (kept.get("merged_from") or []):
            kept["merged_from"] = [s for s in kept["merged_from"] if s != lead.subscriber_id]
        other.metadata_json = kept


# What an attachment can be besides a file: these stay when the files of a message go.
_NOT_FILES = {"source", "actions", "article", "ticket", "ask_file"}


async def delete_files(db: AsyncSession, lead: Lead, message: Message) -> list[str] | None:
    """Permanently delete the photos and files of one message. Its words stay; a message that was
    only a file goes completely, also from the pins and stars. Both sides see it at once.
    The caller has locked the contact.

    Returns the Cloudinary links for schedule_media_cleanup, or None if it holds no file."""
    from app.services.media.cleanup import files_of_message, forget_cached

    files = [
        a
        for a in message.attachments or []
        if isinstance(a, dict)
        and a.get("type") not in _NOT_FILES
        and (a.get("url") or (a.get("payload") or {}).get("url"))
    ]
    if not files:
        return None
    media_urls = await files_of_message(db, message)
    if message.mid:
        await forget_cached(db, [message.mid])
    left = [a for a in message.attachments if a not in files]
    gone = not (message.text or "").strip() and not left
    data = {
        "message_id": message.id,
        "gone": gone,
        "attachments": left,
        "at_ms": message.created_at_ms,
        "files": [
            {
                "type": a.get("type"),
                "url": a.get("url") or (a.get("payload") or {}).get("url"),
                "ask": a.get("ask"),
            }
            for a in files
        ],
    }
    if gone:
        await db.delete(message)
        meta = dict(lead.metadata_json or {})
        for kept in ("pinned_messages", "starred_messages"):
            if meta.get(kept):
                meta[kept] = [k for k in meta[kept] if k.get("message_id") != data["message_id"]]
        lead.metadata_json = meta
    else:
        message.attachments = left
    chats = {lead.subscriber_id, message.subscriber_id}  # a merged chat: its visitor sees it too
    project_id = lead.project_id
    await db.commit()
    for chat in chats:
        # In merged chats the other visitor must never get this one's links.
        shown = data if chat == message.subscriber_id else {**data, "files": []}
        await publish_inbox_event(project_id, chat, "files.deleted", shown)
    return media_urls


async def delete_conversation(
    db: AsyncSession, project_id: int, subscriber_id: str, *, with_merged: bool = False
) -> list[str]:
    """Permanently delete a contact's conversation: the contact, messages, tickets, tags and the
    team's notifications about it. `with_merged` (for the team) also deletes the chats merged
    into it, as they show as one. A visitor deleting their own chat never deletes another one.

    Returns the chat's Cloudinary file links: pass them to schedule_media_cleanup, which
    deletes the ones nothing else uses any more.
    """
    from app.services.media.cleanup import conversation_media, forget_cached

    lead = await db.scalar(
        select(Lead).where(Lead.project_id == project_id, Lead.subscriber_id == subscriber_id)
    )
    merged_urls: list[str] = []
    if lead is not None and with_merged:
        for other in list((lead.metadata_json or {}).get("merged_from") or []):
            merged_urls += await delete_conversation(db, project_id, str(other))
    media_urls, mids = await conversation_media(db, project_id, subscriber_id)
    media_urls += merged_urls
    if lead is not None:
        await _unmerge(db, project_id, lead)
        await _forget_person(db, project_id, lead)
    await db.execute(
        delete(Notification).where(
            Notification.project_id == project_id, Notification.subscriber_id == subscriber_id
        )
    )
    tell_after_commit(db, "bell.read")
    photo_copy = (lead.metadata_json or {}).get("photo_copy_url") if lead is not None else None
    if photo_copy:
        media_urls.append(str(photo_copy))  # our copy of their profile photo
    await forget_cached(db, mids)
    await db.execute(
        delete(Message).where(
            Message.project_id == project_id, Message.subscriber_id == subscriber_id
        )
    )
    await db.execute(
        delete(LeadTag).where(
            LeadTag.project_id == project_id, LeadTag.subscriber_id == subscriber_id
        )
    )
    # Automations forget them too: no follow-ups, and a new chat can go through them again.
    from app.models.flow import Flow, FlowLog, FlowRun, FlowStart

    project_flows = select(Flow.id).where(Flow.project_id == project_id)
    for table in (FlowRun, FlowStart, FlowLog):
        await db.execute(
            delete(table).where(
                table.subscriber_id == subscriber_id, table.flow_id.in_(project_flows)
            )
        )
    from app.models.scheduled_reply import ScheduledReply

    await db.execute(
        delete(ScheduledReply).where(
            ScheduledReply.project_id == project_id,
            ScheduledReply.subscriber_id == subscriber_id,
        )
    )
    await db.execute(
        delete(Lead).where(Lead.project_id == project_id, Lead.subscriber_id == subscriber_id)
    )
    await db.commit()
    # Open dashboards drop the thread; the visitor's widget starts a fresh chat.
    await publish_inbox_event(project_id, subscriber_id, "conversation.deleted", {})
    return media_urls


