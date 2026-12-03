"""In-process async message bus.

An in-memory queue bus is enough for one process and keeps the framework
dependency-free. The interface is deliberately small so a Redis or NATS
transport can implement the same four methods later.

Note on loops: asyncio queues belong to the loop that created them. Because a
runtime can be run more than once (``atlas.run()`` calls ``asyncio.run`` each
time), every queue is tagged with its loop and transparently replaced when the
loop changes. Without this, a second run would await a queue nobody feeds.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .errors import Timeout, UnknownRecipient
from .model import AgentMessage

QueueEntry = tuple[asyncio.AbstractEventLoop, "asyncio.Queue[AgentMessage]"]


class EventBus:
    def __init__(self) -> None:
        self._queues: dict[str, QueueEntry] = {}
        self.delivered = 0

    # -- loop-aware queue plumbing -------------------------------------
    @staticmethod
    def _loop() -> asyncio.AbstractEventLoop:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.new_event_loop()

    def _queue_for(self, name: str, create: bool) -> asyncio.Queue[AgentMessage] | None:
        loop = self._loop()
        entry = self._queues.get(name)
        if entry is not None and entry[0] is loop:
            return entry[1]
        if not create:
            return None
        queue: asyncio.Queue[AgentMessage] = asyncio.Queue()
        self._queues[name] = (loop, queue)
        return queue

    def register(self, name: str) -> asyncio.Queue[AgentMessage]:
        queue = self._queue_for(name, create=True)
        assert queue is not None
        return queue

    def unregister(self, name: str) -> None:
        self._queues.pop(name, None)

    def registered(self) -> list[str]:
        return sorted(self._queues)

    # -- messaging -----------------------------------------------------
    async def publish(self, message: AgentMessage) -> int:
        """Deliver to one recipient, or to everyone except the sender."""
        if message.recipient is not None:
            queue = self._queue_for(message.recipient, create=False)
            if queue is None:
                raise UnknownRecipient(
                    f"no agent registered as {message.recipient!r} in this loop; "
                    f"known: {self.registered()}")
            queue.put_nowait(message)
            self.delivered += 1
            return 1

        count = 0
        for name in list(self._queues):
            if name == message.sender:
                continue
            queue = self._queue_for(name, create=False)
            if queue is None:
                continue
            queue.put_nowait(message)
            count += 1
            self.delivered += 1
        return count

    async def receive(self, name: str, timeout: float | None = None) -> AgentMessage:
        queue = self._queue_for(name, create=True)
        assert queue is not None
        try:
            if timeout is None:
                return await queue.get()
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            raise Timeout(f"{name} received nothing within {timeout}s") from None

    def inbox_size(self, name: str) -> int:
        queue = self._queue_for(name, create=False)
        return queue.qsize() if queue else 0

    def clear(self) -> None:
        for _loop, queue in self._queues.values():
            while not queue.empty():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
