"""Whose turn it is in one chat: every message is answered once, and never twice.

Messages wait here while the bot is busy with the one before, and are then answered together.
If the server stops halfway, the job runs again: this knows what is already answered, and
whether an answer was going out at that very moment."""

import json

from app.core.redis import get_redis

HOUR = 3600
DAY = 86_400


class Turn:
    def __init__(self, project_id: int, subscriber_id: str) -> None:
        base = f"instaflow:{project_id}:turn:{subscriber_id}"
        self._waiting, self._done, self._sending = f"{base}:waiting", f"{base}:done", f"{base}:out"
        self._taken: list[str] = []

    async def join(self, text: str, at_ms: int) -> str | None:
        """Wait for an answer. None: this message already has one (the job was run again)."""
        me = json.dumps([at_ms, text])
        if await get_redis().sismember(self._done, me):  # type: ignore[misc]
            return None
        await get_redis().zadd(self._waiting, {me: at_ms})
        await get_redis().expire(self._waiting, HOUR)
        return me

    async def take(self, me: str) -> list[tuple[int, str]]:
        """Everything waiting, oldest first. Empty: `me` was answered with the one before."""
        self._taken = [str(m) for m in await get_redis().zrange(self._waiting, 0, -1)]
        if me not in self._taken:
            self._taken = []
        return [(int(at), str(text)) for at, text in map(json.loads, self._taken)]

    async def sending(self) -> None:
        if self._taken:
            await get_redis().set(self._sending, json.dumps(self._taken), ex=DAY)

    async def not_sent(self) -> None:
        await get_redis().delete(self._sending)

    async def finish(self, *only: str) -> None:
        """What was taken is dealt with."""
        await self._settle(list(only) or self._taken)

    async def was_cut_off(self) -> bool:
        """The server stopped while an answer was going out: it may have arrived or not. Those
        messages are left to a person, as sending again could say everything twice."""
        unsure = await get_redis().get(self._sending)
        if not unsure:
            return False
        await self._settle(json.loads(unsure))
        return True

    async def _settle(self, members: list[str]) -> None:
        async with get_redis().pipeline(transaction=True) as pipe:
            if members:
                pipe.sadd(self._done, *members)
                pipe.expire(self._done, DAY)
                pipe.zrem(self._waiting, *members)
            pipe.delete(self._sending)
            await pipe.execute()
