"""How much the bot may send on each channel, and how much of it is used (Channels cards)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_project_manager, load_project
from app.core.database import get_db
from app.core.live import tell_after_commit
from app.core.redis import dms_this_hour
from app.models.project import Project
from app.services import bot_limits
from app.services.audit import audited
from app.services.project_lock import lock_project

router = APIRouter(
    prefix="/api/projects/{project_id}/limits",
    tags=["limits"],
    dependencies=[Depends(get_project_manager)],
)

Number = Annotated[int | None, Field(default=None, strict=True)]


class LimitsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    whatsapp_person_hour: Number
    instagram_person_hour: Number
    instagram_hour: Number
    email_person_hour: Number
    email_day: Number


async def _view(project: Project) -> dict[str, Any]:
    numbers = {}
    for name in LimitsUpdate.model_fields:
        default, most = bot_limits.bounds(name)
        numbers[name] = {
            "value": bot_limits.limit(project, name), "default": default, "min": 1, "max": most,
        }
    reached = {
        c: await bot_limits.reached_lately(project.id, c)
        for c in ("whatsapp", "instagram", "email")
    }
    return {
        "limits": numbers,
        "channels": {
            "whatsapp": {"reached": reached["whatsapp"]},
            "instagram": {
                "reached": reached["instagram"],
                "sent": await dms_this_hour(project.id),
            },
            "email": {
                "reached": reached["email"],
                "sent": await bot_limits.emails_sent(project.id),
            },
        },
    }


@router.get("")
async def get_limits(project_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return await _view(await load_project(db, project_id))


@router.patch("", dependencies=[Depends(audited("Changed the limits", merge=True))])
async def change_limits(
    project_id: int, body: LimitsUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    project = await load_project(db, project_id)
    await lock_project(db, project)  # a teammate may be saving something else right now
    kept = dict(project.limits or {})
    for name, value in body.model_dump(exclude_unset=True).items():
        default, most = bot_limits.bounds(name)
        if value is None or value == default:
            kept.pop(name, None)  # the usual number, also if that changes one day
        elif 1 <= value <= most:
            kept[name] = value
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Choose a number from 1 to {most}.",
            )
    project.limits = kept
    tell_after_commit(db, "projects")
    await db.commit()
    return await _view(project)
