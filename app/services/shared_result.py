"""Numbers that take a moment to count: counted once for everyone who asks at the same time."""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from typing import Any, TypeVar
from weakref import WeakValueDictionary

from app.core.redis import get_redis

T = TypeVar("T")

# One count at a time for each question. (Forgotten once nobody is waiting for it.)
_counting: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def shared_result(
    key: str, count: Callable[[], Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    """A slow answer is kept for a few seconds, longer the slower it was, so a whole team with
    the same page open doesn't count the same messages again and again. A quick one is always
    counted afresh."""
    redis = get_redis()
    async with _counting.setdefault(key, asyncio.Lock()):
        if kept := await redis.get(key):
            return dict(json.loads(kept))
        began = time.monotonic()
        result = await count()
        took = time.monotonic() - began
        if took > 0.2:
            await redis.set(key, json.dumps(result), ex=min(30, max(1, round(took * 40))))
    return result


async def in_turns(rows: Iterable[T], at_once: int = 1000) -> AsyncIterator[T]:
    """Go through many rows, letting everyone else's requests in between."""
    for n, row in enumerate(rows, 1):
        yield row
        if n % at_once == 0:
            await asyncio.sleep(0)
