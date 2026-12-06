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
import weakref
from typing import Any

from .errors import NameCollision, Timeout, UnknownRecipient
from .model import AgentMessage

QueueEntry = tuple[asyncio.AbstractEventLoop, "asyncio.Queue[AgentMessage]"]


class EventBus:
    def __init__(self) -> None:
        self._queues: dict[str, QueueEntry] = {}
        self._owners: dict[str, weakref.ref[Any]] = {}
        self.delivered = 0

    # -- loop-aware queue plumbing -------------------------------------
    @staticmethod
    def _current_loop() -> asyncio.AbstractEventLoop | None:
        """The running loop, or None. Never creates one.

        This used to return ``asyncio.new_event_loop()`` when nothing was
        running, which leaked a loop and its self-pipe sockets on every call
        from synchronous code - including from read-only accessors like
        ``inbox_size``, where a loop was neither wanted nor used. Five calls
        leaked five loops and ten file descriptors.
        """
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _queue_for(self, name: str, create: bool) -> asyncio.Queue[AgentMessage] | None:
        loop = self._current_loop()
        entry = self._queues.get(name)
        # With no loop running the caller is synchronous and only wants to
        # look: answer from whichever loop owns the queue.
        if entry is not None and (loop is None or entry[0] is loop):
            return entry[1]
        if not create:
            return None
        if loop is None:
            raise RuntimeError(
                f"cannot register {name!r} with no running event loop: the "
                "queue would be bound to a loop that never runs, and every "
                "message sent to this name would be dropped in silence. "
                "Register from inside the coroutine instead.")
        queue: asyncio.Queue[AgentMessage] = asyncio.Queue()
        self._queues[name] = (loop, queue)
        return queue

    def register(self, name: str,
                 owner: object | None = None) -> asyncio.Queue[AgentMessage]:
        """Claim ``name``'s inbox, optionally on behalf of ``owner``.

        Passing ``owner`` turns a name collision into a
        :class:`~atlas.errors.NameCollision` instead of a silent theft of
        replies - see that class for what goes wrong without it. The claim
        is held by weak reference, so it lapses once the owner is collected
        and a later agent may take the name. Re-claiming by the same owner
        is idempotent, which is what lets an agent restart on a fresh loop.

        Being weak, the claim lasts only as long as something else holds the
        owner. An agent registering from its own ``start()`` outlives the
        call by construction; an owner passed as a temporary is collected on
        return and protects nothing, quietly. Pass the long-lived object.

        ``owner=None`` claims nothing. Such a caller still cannot take a
        name an owner holds, but two unowned callers share a queue as
        before: the bus cannot tell them apart, so it does not pretend to.
        """
        held = self._owners.get(name)
        if held is not None:
            holder = held()
            if holder is None:
                del self._owners[name]
            elif owner is None or holder is not owner:
                raise NameCollision(
                    f"{name!r} is already held by a "
                    f"{type(holder).__name__}. Two holders of one name share "
                    f"one inbox, so a reply goes to whichever awaits first "
                    f"and the other times out with its output dropped in "
                    f"silence. Register under a different name.")
        queue = self._queue_for(name, create=True)
        assert queue is not None
        if owner is not None:
            self._owners[name] = weakref.ref(owner)
        return queue

    def unregister(self, name: str) -> None:
        self._queues.pop(name, None)
        self._owners.pop(name, None)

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
