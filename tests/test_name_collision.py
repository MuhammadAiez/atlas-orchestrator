"""Two holders of one name, refused at the bus rather than at the runtime.

``Atlas`` already refuses a worker called "orchestrator", which is how this
defect was first found. That fix was local to one name on one class. The
defect is not:

    bus = EventBus()
    a = Worker("dupe", bus, ...)
    b = Worker("dupe", bus, ...)

Registration is idempotent per event loop, so ``b`` overwrites nothing - it
is handed *the same queue* as ``a``. Both then await it. One message
arrives, whichever happens to await first takes it, and the other waits out
its timeout while the step whose reply was stolen reports success with its
output dropped.

So the bus refuses a second holder, where there is still someone to tell.
The claim is weak, so a collected owner's name comes free again, and
re-claiming by the same owner stays idempotent - which is what lets an
agent restart on a fresh loop, as every second ``atlas.run()`` does.
"""
from __future__ import annotations

import asyncio
import gc
import unittest
import weakref

from atlas import NameCollision
from atlas.agents import Worker
from atlas.audit import AuditSink
from atlas.budget import Budget
from atlas.bus import EventBus
from atlas.governor import Governor
from atlas.model import AgentMessage
from atlas.policy import Policy
from atlas.tools import ToolRegistry


class Holder:
    """A minimal owner. The bus asks nothing of an owner but identity."""


def worker(bus: EventBus, name: str, capability: str = "x") -> Worker:
    return Worker(name, bus, ToolRegistry(),
                  Governor(policy=Policy(), audit=AuditSink()),
                  Budget(), capability=capability)


class TestTheDefectItself(unittest.TestCase):
    """What went wrong, reproduced at the level the bus can see."""

    def test_two_awaiting_holders_share_one_queue(self):
        """The mechanism of the theft, with the guard bypassed.

        Registered without an owner, which claims nothing - so this is the
        old behaviour exactly. One message, two waiting holders, and the
        second gets nothing. This is the test that says why the guard
        exists; everything below says that it works.
        """
        async def scenario():
            bus = EventBus()
            bus.register("shared")
            got: list[str] = []

            async def consume(tag: str) -> None:
                message = await bus.receive("shared", timeout=0.5)
                got.append(tag)
                del message

            first = asyncio.create_task(consume("A"))
            second = asyncio.create_task(consume("B"))
            await asyncio.sleep(0)
            await bus.publish(AgentMessage(kind="result", sender="x",
                                           recipient="shared", payload={}))
            await asyncio.sleep(0.05)
            for task in (first, second):
                task.cancel()
            return got

        got = asyncio.run(scenario())
        self.assertEqual(got, ["A"], "one holder took it")
        self.assertEqual(len(got), 1, "the other holder got nothing at all")


class TestTheGuardRefuses(unittest.TestCase):
    def test_a_second_owner_is_refused(self):
        async def scenario():
            bus = EventBus()
            held = Holder()          # held: see TestTheClaimIsOnlyAsLong
            bus.register("dupe", owner=held)
            with self.assertRaises(NameCollision) as caught:
                bus.register("dupe", owner=Holder())
            del held
            return str(caught.exception)

        message = asyncio.run(scenario())
        self.assertIn("dupe", message)
        self.assertIn("Holder", message, "says what already holds the name")

    def test_two_workers_of_one_name_are_refused(self):
        """The defect as a caller meets it: no Atlas, no reserved name."""
        async def scenario():
            bus = EventBus()
            first = worker(bus, "dupe", "x")
            second = worker(bus, "dupe", "y")
            await first.start()
            with self.assertRaises(NameCollision):
                await second.start()
            await first.stop()

        asyncio.run(scenario())

    def test_an_unowned_caller_cannot_take_an_owned_name(self):
        """The direction the original probe took: a bare consumer.

        Nothing about ``bus.register("orchestrator")`` looks like theft, and
        that is precisely how the first defect was found.
        """
        async def scenario():
            bus = EventBus()
            held = Holder()
            bus.register("taken", owner=held)
            with self.assertRaises(NameCollision):
                bus.register("taken")
            del held

        asyncio.run(scenario())

    def test_the_message_says_what_to_do(self):
        async def scenario():
            bus = EventBus()
            held = Holder()
            bus.register("n", owner=held)
            with self.assertRaises(NameCollision) as caught:
                bus.register("n", owner=Holder())
            del held
            return str(caught.exception)

        message = asyncio.run(scenario())
        self.assertIn("different name", message)
        self.assertIn("silence", message,
                      "names the consequence, which is why it is an error")


class TestTheGuardPermits(unittest.TestCase):
    """A guard that refuses legitimate use is a worse bug than the one it
    fixes, so each permitted case is pinned."""

    def test_the_same_owner_may_reclaim(self):
        async def scenario():
            bus = EventBus()
            held = Holder()
            first = bus.register("n", owner=held)
            second = bus.register("n", owner=held)
            return first is second

        self.assertTrue(asyncio.run(scenario()),
                        "idempotent, and the same queue")

    def test_an_agent_may_restart_on_a_fresh_loop(self):
        """Every second ``atlas.run()`` is a fresh loop and a fresh queue."""
        bus = EventBus()
        agent = worker(bus, "solo")

        async def cycle():
            await agent.start()
            await agent.stop()

        for _ in range(3):
            cycle_result = asyncio.run(cycle())
            del cycle_result

    def test_unowned_callers_still_share_as_before(self):
        """Two unowned registrations are indistinguishable to the bus.

        It cannot tell a second holder from the same one twice, so it does
        not pretend to: this stays permitted, and
        ``test_two_awaiting_holders_share_one_queue`` shows what it costs.
        An owner is how a caller opts into being protected.
        """
        async def scenario():
            bus = EventBus()
            first = bus.register("shared")
            second = bus.register("shared")
            return first is second

        self.assertTrue(asyncio.run(scenario()))

    def test_distinct_names_are_untouched(self):
        async def scenario():
            bus = EventBus()
            for name in ("a", "b", "c"):
                bus.register(name, owner=Holder())
            return bus.registered()

        self.assertEqual(asyncio.run(scenario()), ["a", "b", "c"])


class TestTheClaimIsWeak(unittest.TestCase):
    def test_a_collected_owners_name_comes_free(self):
        async def scenario():
            bus = EventBus()
            held = Holder()
            tracked = weakref.ref(held)
            bus.register("recycled", owner=held)
            del held
            gc.collect()
            self.assertIsNone(tracked(), "the owner really was collected")
            bus.register("recycled", owner=Holder())  # must not raise

        asyncio.run(scenario())

    def test_unregister_releases_the_claim(self):
        async def scenario():
            bus = EventBus()
            held = Holder()
            bus.register("n", owner=held)
            bus.unregister("n")
            bus.register("n", owner=Holder())  # must not raise
            del held

        asyncio.run(scenario())


class TestTheOrchestratorHoldsItsOwnName(unittest.TestCase):
    """The holder whose replies were stolen in the first place.

    ``Atlas`` refuses a *worker* called "orchestrator", so the collision
    cannot be reached through the public API. That check is one name on one
    class; the claim below is the general one, and it is live only while a
    run is in flight - which is the only time it matters. So it is probed
    from inside a running plan, from a tool, at the moment the orchestrator
    is waiting on the very queue a second holder would take.
    """

    def test_its_name_is_claimed_while_a_run_is_in_flight(self):
        from atlas import Atlas, Step
        from atlas.runtime import ORCHESTRATOR_NAME
        from tests.helpers import temp_workspace

        seen: list[str] = []

        with temp_workspace() as workspace:
            atlas = Atlas(workspace=workspace)

            def probe() -> dict:
                # Running inside the loop, mid-plan: exactly the state the
                # original defect was created in.
                try:
                    atlas.bus.register(ORCHESTRATOR_NAME)
                except NameCollision as refused:
                    seen.append(str(refused))
                    return {"refused": True}
                seen.append("NOT REFUSED")
                return {"refused": False}

            try:
                atlas.tool("probe", probe)
                atlas.worker("prober", capability="probing")
                atlas.plan([Step("probing", "probe", {}, label="p")])
                result = atlas.run("try to take the orchestrator's name")
                self.assertTrue(result.ok, "the run itself must still pass")
            finally:
                atlas.close()

        self.assertEqual(len(seen), 1, "the tool ran exactly once")
        self.assertIn(ORCHESTRATOR_NAME, seen[0])
        self.assertIn("silence", seen[0])


class TestTheClaimIsOnlyAsLongAsTheOwner(unittest.TestCase):
    """The limit of the guard, stated rather than discovered later.

    The claim is a weak reference, so it protects a name only while
    something else holds the owner. In the library the owner is always the
    agent itself, registering from its own ``start()`` - it outlives the
    call by construction. An owner passed as a temporary does not, and the
    guard goes quiet without saying so.

    This is the one case where the guard fails the way the defect it fixes
    does, so it is written down here instead of being left to be found.
    """

    def test_a_temporary_owner_claims_nothing(self):
        async def scenario():
            bus = EventBus()
            bus.register("n", owner=Holder())   # collected on return
            bus.register("n", owner=Holder())   # and so this is permitted

        asyncio.run(scenario())      # no NameCollision: documented, not ideal

    def test_an_agent_owner_outlives_its_registration(self):
        """Why the limit above does not reach the library's own holders."""
        async def scenario():
            bus = EventBus()
            agent = worker(bus, "held-by-caller")
            await agent.start()
            tracked = weakref.ref(agent)
            gc.collect()
            self.assertIsNotNone(tracked(), "still alive while registered")
            with self.assertRaises(NameCollision):
                bus.register("held-by-caller")
            await agent.stop()

        asyncio.run(scenario())


class TestItIsStillTheSameBus(unittest.TestCase):
    """The guard must not change delivery, only who may claim a name."""

    def test_a_message_still_reaches_its_owner(self):
        async def scenario():
            bus = EventBus()
            held = Holder()
            bus.register("alice", owner=held)
            await bus.publish(AgentMessage(kind="task", sender="bob",
                                           recipient="alice",
                                           payload={"n": 1}))
            message = await bus.receive("alice", timeout=0.5)
            del held
            return message.payload

        self.assertEqual(asyncio.run(scenario()), {"n": 1})

    def test_a_broadcast_still_skips_its_sender(self):
        async def scenario():
            bus = EventBus()
            owners = [Holder(), Holder()]
            bus.register("alice", owner=owners[0])
            bus.register("bob", owner=owners[1])
            count = await bus.publish(
                AgentMessage(kind="event", sender="alice", payload={}))
            sizes = (bus.inbox_size("alice"), bus.inbox_size("bob"))
            del owners
            return count, sizes

        count, sizes = asyncio.run(scenario())
        self.assertEqual(count, 1)
        self.assertEqual(sizes, (0, 1))


if __name__ == "__main__":
    unittest.main()
