"""Relay a Redis Pub/Sub channel to a WebSocket until the client disconnects.

Every open chat and dashboard in this process shares one Redis connection. With one each, ten
thousand open chats used up all the connections Redis allows, and the whole app stopped.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import redis.asyncio as aioredis
from fastapi import WebSocket

from app.core.redis import get_redis

logger = logging.getLogger(__name__)

# Keeps the shared connection listening while no chat is open.
_IDLE_CHANNEL = "instaflow:hub"
# Events waiting for one slow browser. It is cut off after that, reconnects and catches up.
_MAX_WAITING = 500

Listener = asyncio.Queue[str | None]  # None: stop, the browser has to reconnect


class _Hub:
    """One Redis connection, handing each channel's events to whoever listens in this process."""

    def __init__(self, redis: aioredis.Redis) -> None:
        self.redis = redis
        self.loop = asyncio.get_running_loop()
        self.closed = False
        self._pubsub = redis.pubsub()
        self._listeners: dict[str, set[Listener]] = {}
        self._lock = asyncio.Lock()
        self._reader: asyncio.Task[None] | None = None

    async def listen(self, channel: str) -> Listener:
        queue: Listener = asyncio.Queue()
        async with self._lock:
            if self._reader is None:
                await self._pubsub.subscribe(_IDLE_CHANNEL)
                self._reader = asyncio.create_task(self._read())
            if channel not in self._listeners:
                await self._pubsub.subscribe(channel)
            self._listeners.setdefault(channel, set()).add(queue)
        if self.closed:  # the connection was lost meanwhile
            queue.put_nowait(None)
        return queue

    async def leave(self, channel: str, queue: Listener) -> None:
        async with self._lock:
            queues = self._listeners.get(channel, set())
            queues.discard(queue)
            if not queues and self._listeners.pop(channel, None) is not None and not self.closed:
                await self._pubsub.unsubscribe(channel)

    async def _read(self) -> None:
        try:
            while True:
                message = await self._pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=30.0
                )
                if message and message.get("data"):
                    self._hand_out(str(message["channel"]), message["data"])
        except Exception:
            logger.exception("Lost the live connection to Redis")
        finally:
            await self.close()

    def _hand_out(self, channel: str, data: str) -> None:
        for queue in self._listeners.get(channel, ()):
            if queue.qsize() == _MAX_WAITING:
                queue.put_nowait(None)
            elif queue.qsize() < _MAX_WAITING:
                queue.put_nowait(data)

    async def close(self) -> None:
        """Every browser listening here reconnects, to a new hub."""
        if self.closed:
            return
        self.closed = True
        for queues in self._listeners.values():
            for queue in queues:
                queue.put_nowait(None)
        if self._reader is not None and self._reader is not asyncio.current_task():
            self._reader.cancel()
        with contextlib.suppress(Exception):
            await self._pubsub.aclose()  # type: ignore[no-untyped-call]


_hub: _Hub | None = None


def _get_hub() -> _Hub:
    global _hub
    redis = get_redis()
    if (
        _hub is None
        or _hub.closed
        or _hub.redis is not redis
        or _hub.loop is not asyncio.get_running_loop()
    ):
        _hub = _Hub(redis)
    return _hub


async def close_hub() -> None:
    global _hub
    if _hub is not None:
        await _hub.close()
        _hub = None


async def relay_channel(
    websocket: WebSocket,
    channel: str,
    forward: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    hub = _get_hub()
    queue = await hub.listen(channel)

    async def pump() -> None:
        while (data := await queue.get()) is not None:
            await forward(json.loads(data))

    async def wait_for_disconnect() -> None:
        # Clients never send anything; receive() returns when they go away.
        while (await websocket.receive())["type"] != "websocket.disconnect":
            pass

    tasks = [asyncio.create_task(pump()), asyncio.create_task(wait_for_disconnect())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await hub.leave(channel, queue)
