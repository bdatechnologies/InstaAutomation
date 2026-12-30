"""Which contacts a search, channel, tag and period mean. The Contacts page's list, its counts
and the download all ask here, so they always agree."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import Query
from sqlalchemy import ColumnElement, extract, func, or_, select

from app.core.text import contains
from app.models.lead import Lead, LeadTag

NAMED = ("instagram", "email", "whatsapp", "telegram")
Channel = Literal["all", "web", "instagram", "email", "whatsapp", "telegram"]
Moment = Annotated[int | None, Query(ge=0, le=4_102_444_800_000)]  # ms, up to the year 2100

# When they last wrote, or else when they were added: who is at the top of a list that is cut off.
last_active: ColumnElement[Any] = func.coalesce(
    Lead.last_inbound_at, extract("epoch", Lead.created_at) * 1000
)


def matching(
    project_id: int,
    q: str = "",
    channel: str = "all",
    tag: str = "",
    from_ms: int | None = None,
    to_ms: int | None = None,
) -> list[ColumnElement[bool]]:
    """Conditions on Lead. The period is when they were added, as the page's calendar says."""
    wanted: list[ColumnElement[bool]] = [Lead.project_id == project_id]
    search = q.strip().lstrip("@")
    if search:
        pattern = contains(search)
        wanted.append(
            or_(
                *(
                    column.ilike(pattern, escape="\\")
                    for column in (Lead.username, Lead.first_name, Lead.email)
                )
            )
        )
    if channel == "web":  # anything unknown counts as a website chat, as on the page
        wanted.append(Lead.channel.not_in(NAMED))
    elif channel != "all":
        wanted.append(Lead.channel == channel)
    if tag:
        wanted.append(
            Lead.subscriber_id.in_(
                select(LeadTag.subscriber_id).where(
                    LeadTag.project_id == project_id, LeadTag.tag == tag
                )
            )
        )
    if from_ms is not None:
        wanted.append(Lead.created_at >= datetime.fromtimestamp(from_ms / 1000, UTC))
    if to_ms is not None:
        wanted.append(Lead.created_at < datetime.fromtimestamp(to_ms / 1000, UTC))
    return wanted
