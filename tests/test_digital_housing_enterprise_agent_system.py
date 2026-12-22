"""The Digital Housing enterprise, rule by rule.

The run holds 37 outcomes with 27 processes. These tests reach each
mechanism on its own. The agents' logic runs here against a bus that only
writes things down, and confinement is tested in processes of its own,
because an audit hook cannot be taken off again.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from atlas.systems import digital_housing_enterprise_agent_system as dh
from atlas.systems import digital_housing_services as sv


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)


class FakeBus:
    """Records what a service publishes, and delivers nothing."""

    def __init__(self, *args: object) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.heard: list[str] = []

    def publish(self, subject: str, body: dict) -> None:
        self.sent.append((subject, json.loads(json.dumps(body))))

    def subscribe(self, subject: str) -> None:
        self.heard.append(subject)

    def flush(self) -> None:
        pass

    def take(self, part: str) -> list[dict]:
        """What was sent on subjects containing ``part``, removed."""
        found = [b for s, b in self.sent if part in s]
        self.sent = [(s, b) for s, b in self.sent if part not in s]
        return found


def service(kind: type, agent: str, **config: object):
    base = {"name": "me", "agent": agent, "password": "", "bus": None,
            "domain": "design"}
    with mock.patch.object(sv, "NatsClient", FakeBus):
        return kind({**base, **config})


HOUSES = sv.lay_out(6, dh.SEED)


class TestTheRun(_Folder):
    def test_every_outcome_holds_and_the_society_is_left_behind(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dh.main(["--workspace", str(self.folder)])
        self.assertEqual(code, 0, out.getvalue()[-3000:])
        self.assertIn("all 37 blueprint outcomes held", out.getvalue())
        self.assertEqual((self.folder / "society.png").read_bytes()[:4],
                         b"\x89PNG")
        self.assertGreater(len(sv.from_glb(
            (self.folder / "society.glb").read_bytes())), 100)

    def test_the_blueprint_lists_without_running(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(dh.main(["--blueprint"]), 0)
        self.assertIn("a designer that hangs has its task moved",
                      out.getvalue())
        self.assertNotIn("[ok", out.getvalue())

    def test_a_task_that_kills_every_worker_ends_in_an_error(self):
        """Not in silence. The first draft of this system waited for ever."""
        app = dh.Enterprise(self.folder, stall_after=0.3)
        try:
            with mock.patch.object(dh, "WORKERS", {
                    **dh.WORKERS, "3DDesigner": ("design", 2)}):
                app.start()
            real = app.control._start

            def still_broken(container):
                if container.agent == "3DDesigner":
                    container.config["fault"] = {"exit_on": 1}
                real(container)

            app.control._start = still_broken
            for name in ("3ddesigner-1", "3ddesigner-2"):
                app.control.replace(name, time.time() + 60)
            app.control.wait_ready(["3ddesigner-1", "3ddesigner-2"])
            with self.assertRaisesRegex(dh.HousingError,
                                        "3DDesigner stalled 5 times"):
                app.commission(dh.brief_for(dh.SEED), limit=60)
        finally:
            app.stop()


# ---------------------------------------------------------------------------
# Rule 1
# ---------------------------------------------------------------------------

class TestRuleOneApproval(_Folder):
    KEY = b"k" * 32

    def setUp(self) -> None:
        super().setUp()
        self.log = dh.PermanentLog(self.folder / "log.db")
        self.addCleanup(self.log.close)
        self.approvals = dh.Approvals(self.KEY, self.log)
        self.society = dh.SocietyNetwork(dh.DIAGRAM, dh.STARTING_RULES,
                                         self.approvals)
        self.addCleanup(self.society.server.stop)
        self.boss = service(sv.Orchestrator, dh.ORCHESTRATOR,
                            approval_key=self.KEY.hex(), diagram=dh.DIAGRAM)

    def decide(self, kind: str, change: dict, evidence: dict) -> dict:
        self.boss.decide("security", {"id": "r", "kind": kind,
                                      "change": change, "evidence": evidence})
        [reply] = self.boss.bus.take("decision")
        return reply

    def patch(self, rule: str, host: str = "ledger-db") -> dict:
        return {"host": host, "rule": rule}

    GOOD = "-I INPUT -p tcp ! -s 10.20.0.21 --dport 5432 -j DROP"
    GAP = {"gap": {"host": "ledger-db", "port": 5432}}

    def test_an_approved_patch_is_applied_once(self):
        patch = self.patch(self.GOOD)
        reply = self.decide("patch", patch, self.GAP)
        self.assertTrue(reply["approved"])
        self.assertEqual(self.society.apply(patch, reply["approval"]),
                         {"revision": 1})
        with self.assertRaisesRegex(dh.Refused, "has been used"):
            self.society.apply(patch, reply["approval"])
        self.assertEqual(self.society.revision, 1)

    def test_nothing_else_opens_the_network(self):
        patch = self.patch(self.GOOD)
        approval = self.decide("patch", patch, self.GAP)["approval"]
        other = self.patch("-I INPUT -p tcp --dport 443 -j DROP",
                           "resident-portal")
        cases = {
            "none": (patch, None, "no approval"),
            "other change": (other, approval, "another change"),
            "other kind": (patch, {**approval, "kind": "construction"},
                           "not the orchestrator's"),
            "own digest": (other, {**approval, "digest": sv.digest(other)},
                           "not the orchestrator's"),
            "own key": (other, {
                "id": "a", "kind": "patch", "digest": sv.digest(other),
                "signature": sv.approval_signature(
                    b"guess", "a", "patch", sv.digest(other))},
                "not the orchestrator's")}
        for name, (change, token, reason) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(dh.Refused, reason):
                    self.society.apply(change, token)
        self.assertEqual(self.society.revision, 0)
        self.assertEqual(self.society.rules["resident-portal"], [])

    def test_a_signed_approval_is_for_its_own_kind_of_change(self):
        """Signed by the right key, for this very change, as another kind."""
        change = sv.digest(self.patch(self.GOOD))
        approval = {"id": "a", "kind": "construction", "digest": change,
                    "signature": sv.approval_signature(
                        self.KEY, "a", "construction", change)}
        with self.assertRaisesRegex(dh.Refused, "another change"):
            self.society.apply(self.patch(self.GOOD), approval)

    def test_the_orchestrator_reads_the_rule_against_the_diagram(self):
        portal = {"gap": {"host": "resident-portal", "port": 443}}
        cases = [
            ("-A INPUT -p tcp --dport 5432 -j DROP", self.GAP,
             "it cuts off payment-api"),
            ("-A INPUT -p tcp ! -s 10.20.0.5 --dport 5432 -j DROP", self.GAP,
             "it cuts off payment-api"),
            ("-A INPUT -p tcp --dport 22 -j DROP", self.GAP,
             "it patches something other than the reported gap"),
            ("-A INPUT -p tcp --dport 5432 -j ACCEPT", self.GAP,
             "it leaves the port open to the outside"),
            ("-F", self.GAP, "not a rule this firewall takes: '-F'")]
        for rule, evidence, reason in cases:
            with self.subTest(rule):
                reply = self.decide("patch", self.patch(rule), evidence)
                self.assertEqual((reply["approved"], reply["reason"]),
                                 (False, reason))
                self.assertNotIn("approval", reply)
        reply = self.decide("patch", self.patch(
            "-A INPUT -p tcp --dport 443 -j DROP", "resident-portal"), portal)
        self.assertEqual(reply["reason"], "port 443 is meant to be public")

    def test_a_release_is_approved_on_its_own_evidence(self):
        change = {"house": "H01", "model": "m", "section": "IPE400"}
        check = {"sha": "m", "problems": []}
        stress = {"section": "IPE400", "strength": 0.9, "drift": 0.9}
        self.assertTrue(self.decide("construction", change, {
            "check": check, "stress": stress})["approved"])
        for name, evidence, reason in (
                ("faulty", {"check": {**check, "problems": ["a hole"]},
                            "stress": stress}, "a fault: a hole"),
                ("other model", {"check": {**check, "sha": "n"},
                                 "stress": stress}, "not the model to be"),
                ("other steel", {"check": check, "stress": {
                    **stress, "section": "IPE300"}}, "not the section to be"),
                ("weak", {"check": check, "stress": {
                    **stress, "strength": 1.2}}, "stressed to 120% of yield"),
                ("limp", {"check": check, "stress": {
                    **stress, "drift": 1.3}}, "sways 130% of the limit")):
            with self.subTest(name):
                reply = self.decide("construction", change, evidence)
                self.assertFalse(reply["approved"])
                self.assertIn(reason, reply["reason"])
        self.assertFalse(self.decide("demolition", change, {})["approved"])

    def test_construction_takes_only_an_approved_release(self):
        store = dh.ObjectStore(self.approvals)
        self.addCleanup(store.stop)
        link = sv.Objects(store.address)
        release = {"house": "H01", "model": "m", "section": "IPE400"}
        body = json.dumps(release).encode()
        path = "construction/H01.json"
        with self.assertRaisesRegex(ValueError, "no approval"):
            link.put(path, body)
        approval = self.decide("construction", release, {
            "check": {"sha": "m", "problems": []},
            "stress": {"section": "IPE400", "strength": 0.5, "drift": 0.5}},
        )["approval"]
        with self.assertRaisesRegex(ValueError, "names another house"):
            link.put("construction/H02.json", body, approval)
        link.put(path, body, approval)
        self.assertEqual(link.get(path), body)
        link.put("designs/H01.glb", b"x")
        for bad in ("elsewhere/x", "construction/../designs/x"):
            with self.subTest(bad), self.assertRaises(ValueError):
                link.put(bad, b"{}")


# ---------------------------------------------------------------------------
# Rule 2
# ---------------------------------------------------------------------------

class TestRuleTwoSubjects(_Folder):
    def setUp(self) -> None:
        super().setUp()
        self.log = dh.PermanentLog(self.folder / "log.db")
        self.cluster = dh.RedisCluster()
        self.keeper = dh.StateKeeper(self.log, self.cluster)
        self.bus = dh.Bus(self.log, self.keeper)
        self.control = dh.ControlPlane(self.folder, self.bus, self.log, {})
        for stop in (self.log.close, self.cluster.stop,
                     self.keeper.client.close, self.bus.server.stop):
            self.addCleanup(stop)

    def join(self, name: str, agent: str,
             domain: str | None) -> sv.NatsClient:
        password = self.bus.add_user(
            name, *self.control.permissions(name, agent, domain))
        client = sv.NatsClient(self.bus.server.address, name, password)
        self.addCleanup(client.close)
        return client

    def test_patterns_cover_what_nats_says_they_cover(self):
        for pattern, subject, expected in (
                ("a.b", "a.b", True), ("a.b", "a.c", False),
                ("a.*", "a.b", True), ("a.*", "a.b.c", False),
                ("a.*", "a", False), ("a.>", "a.b.c", True),
                ("a.>", "a", False), ("a.*", "a.>", False),
                ("a.*", "a.*", True), ("a.b", "a.*", False),
                ("a.>", "a.*.c", True), ("a.b", "a.b.c", False)):
            with self.subTest(f"{pattern} {subject}"):
                self.assertEqual(dh.covers(pattern, subject), expected)

    def test_a_result_reaches_its_own_supervisor(self):
        boss = self.join("design-supervisor", "DesignSupervisor (L1)",
                         "design")
        other = self.join("finance-supervisor", "FinanceSupervisor (L1)",
                          "finance")
        boss.subscribe("design.supervisor.>")
        other.subscribe("finance.supervisor.>")
        boss.flush()
        other.flush()
        worker = self.join("w-1", "3DDesigner", "design")
        worker.publish("design.supervisor.result.w-1", {"id": "x"})
        worker.flush()
        self.assertEqual(boss.next(5), ("design.supervisor.result.w-1",
                                        {"id": "x"}))
        other.flush()
        self.assertIsNone(other.next(0.05))

    def test_every_level_is_refused_outside_its_own_subjects(self):
        cases = [
            ("w-1", "3DDesigner", "design",
             ["finance.supervisor.task.w-1", "design.supervisor.task.w-2",
              "design.supervisor.result.w-2", "design.supervisor.decision",
              "orchestrator.done", "orchestrator.request.design"],
             ["design.supervisor.>", "design.supervisor.task.w-2", ">",
              "design.supervisor.task.*"]),
            ("design-supervisor", "DesignSupervisor (L1)", "design",
             ["finance.supervisor.task.p", "orchestrator.report.finance",
              "design.supervisor.decision", "design.supervisor.result.w-1"],
             ["finance.supervisor.>", "orchestrator.>"]),
            ("design-sidecar", dh.SIDECAR, "design",
             ["finance.supervisor.task.p", "design.supervisor.result.w-1",
              "design.supervisor.decision"], ["design.supervisor.>"])]
        for name, agent, domain, publish, subscribe in cases:
            client = self.join(name, agent, domain)
            for act, subjects in (("Publish", publish),
                                  ("Subscription", subscribe)):
                for subject in subjects:
                    with self.subTest(f"{name} {act} {subject}"):
                        client.errors.clear()
                        if act == "Publish":
                            client.publish(subject, {})
                        else:
                            client.subscribe(subject)
                        client.flush()
                        self.assertEqual(client.errors, [
                            f'Permissions Violation for {act} to '
                            f'"{subject}"'])
        self.assertEqual(self.log.rows("message"), [])
        self.assertEqual(len(self.log.rows("refused")), 20)

    def test_a_password_is_needed_and_is_good_for_one_start(self):
        self.join("w-1", "3DDesigner", "design")
        old = self.bus.users["w-1"].password
        self.bus.add_user("w-1", [], [])
        for user, password in (("w-1", old), ("w-1", ""), ("nobody", "x")):
            with self.subTest(user), self.assertRaisesRegex(
                    sv.BusClosed, "Authorization Violation"):
                sv.NatsClient(self.bus.server.address, user, password)

    def test_a_message_that_breaks_the_bus_is_not_hidden(self):
        """The run fails on these. It cannot if nothing writes them down."""
        client = self.join("w-1", "3DDesigner", "design")
        client._send(b"PUB design.supervisor.beat.w-1 1\r\n{\r\n")
        with self.assertRaises(sv.BusClosed):
            client.flush()
        self.assertEqual(len(self.bus.server.errors), 1)
        self.assertIn("JSONDecodeError", self.bus.server.errors[0])

    def test_a_refusal_survives_what_the_client_had_already_sent(self):
        """The bus hangs up after an error, with the client still talking.

        Closing with unread input resets the connection, and the reset can
        overtake the error. Windows lost that race on this system's first
        run there. The pause makes the late message late every time.
        """
        for opening, late in ((b'CONNECT {"user":"x","pass":"y"}\r\n',
                               b"PING\r\n"),
                              (b"SUB a 1\r\n", b"PING\r\n" * 50)):
            with self.subTest(opening), socket.create_connection(
                    self.bus.server.address, timeout=5) as raw:
                raw.sendall(opening)
                time.sleep(0.2)
                raw.sendall(late)
                time.sleep(0.2)
                raw.sendall(late)
                raw.shutdown(socket.SHUT_WR)
                text = b""
                while chunk := raw.recv(4096):
                    text += chunk
                self.assertTrue(text.endswith(
                    b"-ERR 'Authorization Violation'\r\n"), text)

    def test_a_reset_is_reported_as_the_bus_closing(self):
        for errors, words in (([], "reset"), (["Authorization Violation"],
                                             "^Authorization Violation$")):
            client = self.join("w-1", "3DDesigner", "design")
            client.errors = errors
            with mock.patch.object(client, "sock") as sock:
                sock.recv.side_effect = ConnectionResetError("reset")
                sock.sendall.side_effect = ConnectionResetError("reset")
                for act in (client.flush, client._fill):
                    with self.subTest(errors), self.assertRaisesRegex(
                            sv.BusClosed, words):
                        act()

    def test_a_client_that_skips_connect_is_dropped(self):
        with socket.create_connection(self.bus.server.address,
                                      timeout=5) as raw:
            raw.sendall(b"PUB design.supervisor.order 2\r\n{}\r\n")
            text = b""
            while chunk := raw.recv(4096):
                text += chunk
        self.assertIn(b"Authorization Violation", text)
        self.assertEqual(self.log.rows("message"), [])


# ---------------------------------------------------------------------------
# Rule 3
# ---------------------------------------------------------------------------

class TestRuleThreeTheLogAndTheState(_Folder):
    def setUp(self) -> None:
        super().setUp()
        self.log = dh.PermanentLog(self.folder / "log.db")
        self.cluster = dh.RedisCluster()
        self.keeper = dh.StateKeeper(self.log, self.cluster)
        self.keeper.drill = {"off": True}
        for stop in (self.log.close, self.keeper.client.close,
                     self.cluster.stop):
            self.addCleanup(stop)

    def say(self, subject: str, **body: object) -> None:
        at = self.log.record("message", "x", subject, json.dumps(body))
        self.keeper.on_message(subject, body, at)

    def give(self, ident: str, worker: str, attempt: int = 1) -> None:
        self.say(f"design.supervisor.task.{worker}", id=ident,
                 agent="3DDesigner", attempt=attempt, params={"n": ident})

    def test_the_log_takes_new_rows_only(self):
        self.log.record("a", "b", "c", "d")
        for statement in ("UPDATE records SET body = 'x'",
                          "DELETE FROM records"):
            with self.subTest(statement), self.assertRaisesRegex(
                    sqlite3.IntegrityError, "the log is permanent"):
                self.log.db.execute(statement)
        self.assertEqual(self.log.rows()[0]["body"], "d")

    def test_state_follows_tasks_beats_and_results(self):
        self.give("t1", "w-1")
        self.say("design.supervisor.beat.w-1", id="t1", attempt=1, progress=3)
        self.assertEqual(self.keeper.snapshot("design")["t1"]["progress"], 3)
        before = self.keeper.snapshot("design")["t1"]["changed"]
        self.say("design.supervisor.beat.w-1", id="t1", attempt=1, progress=3)
        self.assertEqual(self.keeper.snapshot("design")["t1"]["changed"],
                         before, "a beat with no progress is not progress")
        self.say("design.supervisor.result.w-1", id="t1", attempt=1)
        self.assertEqual(self.keeper.snapshot("design"), {})

    def test_an_old_attempt_changes_nothing(self):
        self.give("t1", "w-1")
        self.give("t1", "w-2", attempt=2)
        self.say("design.supervisor.beat.w-1", id="t1", attempt=1, progress=9)
        self.say("design.supervisor.result.w-1", id="t1", attempt=1)
        self.say("design.supervisor.result.w-1", id="t1", attempt=2)
        state = self.keeper.snapshot("design")["t1"]
        self.assertEqual((state["worker"], state["progress"]), ("w-2", 0))

    def test_a_task_given_up_leaves_the_state(self):
        self.give("t1", "w-1")
        self.say("design.supervisor.abandoned.car", id="t1", attempts=5)
        self.assertEqual(self.keeper.snapshot("design"), {})

    def test_the_log_alone_restores_a_wiped_cluster(self):
        for n in range(5):
            self.give(f"t{n}", f"w-{n}")
        self.say("design.supervisor.result.w-1", id="t1", attempt=1)
        self.say("design.supervisor.beat.w-2", id="t2", attempt=1, progress=2)
        self.give("t3", "w-9", attempt=2)
        before = self.keeper.snapshot("design")
        self.assertEqual(len(before), 4)
        for node in self.cluster.nodes:
            node.execute(["FLUSHALL"])
        self.assertEqual(self.keeper.snapshot("design"), {})
        self.keeper.recover()
        self.assertEqual(self.keeper.snapshot("design"), before)

    def test_a_message_is_logged_before_anyone_hears_it(self):
        bus = dh.Bus(self.log, self.keeper)
        self.addCleanup(bus.server.stop)
        seen = []
        bus.taps.append(lambda subject, body: seen.append(
            [row["subject"] for row in self.log.rows("message")]))
        password = bus.add_user("a", [">"], [])
        client = sv.NatsClient(bus.server.address, "a", password)
        self.addCleanup(client.close)
        client.publish("x.y", {})
        client.flush()
        self.assertEqual(seen, [["x.y"]])

    def test_slots_are_redis_clusters_own(self):
        """12739 is the reference in the Redis Cluster specification's CRC,
        and the rest came from CLUSTER KEYSLOT on a Redis 7.0.15 server."""
        self.assertEqual(sv.crc16(b"123456789"), 0x31C3)
        for key, number in (("foo", 12182), ("inflight:{design}", 8372),
                            ("{user1000}.following", 3443),
                            ("foo{}{bar}", 8363), ("foo{{bar}}zap", 4015)):
            with self.subTest(key):
                self.assertEqual(sv.slot(key), number)

    def test_a_node_sends_a_key_it_does_not_hold_elsewhere(self):
        holders = set()
        for key in ("a", "b", "c", "d", "e", "f"):
            self.keeper.client.command("HSET", key, "f", "1")
            holder = [n for n, node in enumerate(self.cluster.nodes)
                      if key in node.data]
            self.assertEqual(len(holder), 1)
            holders.add(holder[0])
            wrong = self.cluster.addresses[(holder[0] + 1) % 3]
            host, port = self.cluster.addresses[holder[0]]
            with self.assertRaisesRegex(
                    sv.RedisError,
                    f"MOVED {sv.slot(key)} {host}:{port}"):
                self.keeper.client.send(wrong, "HGETALL", key)
        self.assertGreater(len(holders), 1)

    @unittest.skipUnless(shutil.which("redis-cli"), "redis-cli not installed")
    def test_redis_cli_follows_our_redirects(self):
        host, port = self.cluster.addresses[0]
        for key in ("a", "b", "c"):
            subprocess.run(["redis-cli", "-c", "-h", host, "-p", str(port),
                            "HSET", key, "f", key], check=True, timeout=20,
                           capture_output=True)
            self.assertEqual(self.keeper.client.hgetall(key), {"f": key})


# ---------------------------------------------------------------------------
# Rule 4
# ---------------------------------------------------------------------------

class TestRuleFourHealing(unittest.TestCase):
    WORKERS = {"3DDesigner": ["d-1", "d-2", "d-3"], "LayoutGenerator": ["l-1"]}

    def sidecar(self, running: dict[str, tuple[str, str, float]]):
        """A side-car over tasks given as agent, worker and last change."""
        with mock.patch.object(sv, "RedisClient"):
            car = service(sv.SideCar, dh.SIDECAR, redis=[],
                          workers=self.WORKERS, stall_after=2.0)
        car.redis.hgetall = lambda key: {
            ident: json.dumps({"agent": agent, "worker": worker, "attempt": 1,
                               "params": {}, "changed": changed})
            for ident, (agent, worker, changed) in running.items()}
        return car

    def moves(self, running, now: float = 10.0) -> dict[str, str]:
        car = self.sidecar(running)
        car.sweep(now)
        return {m["id"]: m["to"] for m in car.bus.take("reassigned")}

    def test_only_a_stalled_task_moves(self):
        self.assertEqual(self.moves({
            "t1": ("3DDesigner", "d-1", 7.9),
            "t2": ("3DDesigner", "d-2", 8.1)}), {"t1": "d-3"})

    def test_it_waits_for_a_replica_that_is_working(self):
        self.assertEqual(self.moves({
            "t1": ("3DDesigner", "d-1", 0.0), "t2": ("3DDesigner", "d-2", 9.9),
            "t3": ("3DDesigner", "d-3", 9.9)}), {})

    def test_two_stalled_tasks_do_not_share_a_replica(self):
        found = self.moves({"t1": ("3DDesigner", "d-1", 0.0),
                            "t2": ("3DDesigner", "d-2", 0.0)})
        self.assertEqual(found["t1"], "d-3")
        self.assertNotEqual(found["t1"], found["t2"])

    def test_when_all_are_stalled_none_waits_for_another(self):
        """The first draft counted a stuck replica as busy, for ever."""
        self.assertEqual(self.moves({
            f"t{n}": ("3DDesigner", f"d-{n}", 0.0) for n in (1, 2, 3)}),
            {"t1": "d-1", "t2": "d-2", "t3": "d-3"})

    def test_an_only_worker_gets_its_task_back_when_replaced(self):
        car = self.sidecar({"t1": ("LayoutGenerator", "l-1", 0.0)})
        car.sweep(10.0)
        self.assertEqual([s for s, _ in car.bus.sent], [
            "design.supervisor.reassigned.me", "design.supervisor.replace.me",
            "design.supervisor.task.l-1"])
        self.assertEqual(car.bus.take("replace"),
                         [{"container": "l-1", "since": 0.0}])
        self.assertEqual(car.bus.take("task")[0]["attempt"], 2)

    def supervisor(self):
        boss = service(sv.DesignSupervisor, "DesignSupervisor (L1)",
                       workers=self.WORKERS)
        self.answers: list = []
        boss.free.update(["d-1"])
        boss.issue(sv.Ask("3DDesigner", house={}), self.answers.append)
        [self.task] = boss.bus.take("task.d-1")
        return boss

    def result(self, boss, worker: str, attempt: int, output: str) -> None:
        boss.handle(f"design.supervisor.result.{worker}", {
            "id": self.task["id"], "attempt": attempt, "output": output})

    def moved(self, boss, to: str, attempt: int) -> None:
        boss.handle("design.supervisor.reassigned.car", {
            "id": self.task["id"], "from": "d-1", "to": to,
            "attempt": attempt})

    def test_a_late_result_from_the_stalled_worker_does_not_count(self):
        boss = self.supervisor()
        self.moved(boss, "d-2", 2)
        self.result(boss, "d-1", 1, "late")
        self.result(boss, "d-2", 1, "old attempt")
        self.assertEqual((self.answers, boss.stale), ([], 2))
        self.result(boss, "d-2", 2, "good")
        self.result(boss, "d-2", 2, "again")
        self.assertEqual((self.answers, boss.stale), (["good"], 3))

    def test_a_task_is_given_up_after_five_attempts(self):
        car = self.sidecar({"t1": ("3DDesigner", "d-1", 0.0)})
        [text] = car.redis.hgetall("").values()
        for attempt, given_up in ((4, False), (5, True)):
            task = {**json.loads(text), "attempt": attempt}
            car.redis.hgetall = lambda key: {"t1": json.dumps(task)}
            car.sweep(10.0)
            self.assertEqual(bool(car.bus.take("abandoned")), given_up)
            self.assertEqual(bool(car.bus.take("task")), not given_up)

    def test_whoever_asked_is_told_of_a_task_given_up(self):
        boss = self.supervisor()
        boss.handle("design.supervisor.abandoned.car",
                    {"id": self.task["id"], "attempts": 5})
        self.assertIn("stalled 5 times", self.answers[0]["error"])
        self.result(boss, "d-1", 1, "too late")
        self.assertEqual(len(self.answers), 1)

    def test_a_task_waits_for_a_free_worker(self):
        boss = self.supervisor()
        boss.issue(sv.Ask("3DDesigner", house={}), self.answers.append)
        self.assertEqual(boss.bus.take("task"), [])
        boss.handle("design.supervisor.beat.d-3", {"ready": True})
        self.assertEqual(len(boss.bus.take("task.d-3")), 1)


# ---------------------------------------------------------------------------
# Rule 5
# ---------------------------------------------------------------------------

class TestRuleFiveTheLoop(unittest.TestCase):
    GAP = {"host": "ledger-db", "port": 5432}

    def drive(self, scans: list[dict], applied: int = 4) -> dict:
        """Run ``remediate``, answering each verifier task from ``scans``."""
        boss = service(sv.SecuritySupervisor, "SecuritySupervisor (L1)",
                       domain="security", workers={})
        flow = boss.remediate(dict(self.GAP))
        self.asked = []
        ask = flow.send(None)
        scans = list(scans)
        try:
            while True:
                to = ask[0].to
                self.asked.append(to)
                answer = {
                    "PatchRecommenderAgent": {"host": "ledger-db",
                                              "rule": "r"},
                    "Orchestrator (L0)": {"approved": True, "approval": {}},
                    "AnsibleAgent": {"revision": applied}}.get(to)
                if to == "VerifierAgent":
                    answer = scans.pop(0) if scans else {
                        "clean": False, "reason": "open", "revision": 99}
                ask = flow.send([answer])
        except StopIteration as stop:
            return stop.value

    CLEAN = {"clean": True, "reason": "", "revision": 4}

    def test_a_clean_scan_after_the_patch_closes_the_gap(self):
        done = self.drive([self.CLEAN])
        self.assertEqual(done["state"], "closed")
        self.assertEqual(self.asked, ["PatchRecommenderAgent",
                                      "Orchestrator (L0)", "AnsibleAgent",
                                      "VerifierAgent"])

    def test_a_scan_from_before_the_patch_does_not(self):
        done = self.drive([{**self.CLEAN, "revision": 3}, self.CLEAN])
        self.assertEqual([s["closed"] for s in done["history"]],
                         [False, True])

    def test_a_gap_that_stays_open_is_reported_open(self):
        done = self.drive([])
        self.assertEqual((done["state"], len(done["history"])), ("open", 6))

    def test_a_worker_that_fails_stops_the_flow(self):
        with self.assertRaisesRegex(sv.Failed, "no route"):
            sv.Supervisor.need([{"error": "no route"}])

    def test_rules_are_matched_in_order_as_iptables_does(self):
        accept = "-A INPUT -p tcp --dport 5432 -j ACCEPT"
        drop = "-A INPUT -p tcp ! -s 10.20.0.21 --dport 5432 -j DROP"
        insert = drop.replace("-A", "-I")
        outside, inside = "203.0.113.9", "10.20.0.21"
        for rules, source, expected in (
                ([], outside, "ACCEPT"),
                (sv.amend([accept], drop), outside, "ACCEPT"),
                (sv.amend([accept], insert), outside, "DROP"),
                (sv.amend([accept], insert), inside, "ACCEPT"),
                ([drop], inside, "ACCEPT"), ([drop], outside, "DROP")):
            with self.subTest(rules=rules, source=source):
                self.assertEqual(sv.verdict(rules, source, 5432), expected)
        self.assertEqual(sv.verdict([drop], outside, 22), "ACCEPT")

    def test_the_verifier_looks_from_both_sides(self):
        worker = mock.Mock(config={"diagram": dh.DIAGRAM, "society": None})
        for outside, dependant, clean in (("open", "open", False),
                                          ("filtered", "filtered", False),
                                          ("filtered", "open", True)):
            def look(self, source, host, port):
                return {"revision": 1, "state": (
                    outside if source == dh.DIAGRAM["outside"]
                    else dependant)}
            with self.subTest(outside=outside, dependant=dependant), \
                    mock.patch.object(sv.SocietyLink, "__init__",
                                      lambda self, address: None), \
                    mock.patch.object(sv.SocietyLink, "probe", look):
                self.assertEqual(
                    sv.verifier_agent(worker, self.GAP)["clean"], clean)

    def test_the_recommender_learns_from_the_last_round(self):
        worker = mock.Mock(config={"diagram": dh.DIAGRAM})
        refused = {"refused": True, "cut_off": ["payment-api"]}
        missed = {"refused": False, "closed": False}
        for history, rule in (
                ([], "-A INPUT -p tcp --dport 5432 -j DROP"),
                ([refused],
                 "-A INPUT -p tcp ! -s 10.20.0.21 --dport 5432 -j DROP"),
                ([refused, missed],
                 "-I INPUT -p tcp ! -s 10.20.0.21 --dport 5432 -j DROP")):
            self.assertEqual(sv.patch_recommender(
                worker, self.GAP, history)["rule"], rule)


# ---------------------------------------------------------------------------
# Rule 6
# ---------------------------------------------------------------------------

class TestRuleSixContainers(_Folder):
    def confined(self, body: str, allowed: str = "[]") -> str:
        """What ``body`` prints from a process confined to a workspace."""
        workspace = self.folder / "work"
        image = self.folder / "image"
        workspace.mkdir(exist_ok=True)
        image.mkdir(exist_ok=True)
        (image / "service.py").write_bytes(Path(sv.__file__).read_bytes())
        (self.folder / "secret.txt").write_text("secret", encoding="utf-8")
        program = image / "try.py"
        program.write_text(
            "import os, sys, socket\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import service\n"
            "sys.path.pop(0)\n"
            f"service.confine(os.getcwd(), os.path.dirname("
            f"os.path.abspath(__file__)), {allowed})\n"
            f"HOST = {str(self.folder)!r}\n"
            "try:\n"
            + "".join(f"    {line}\n" for line in body.splitlines())
            + "    print('allowed')\n"
            "except Exception as exc:\n"
            "    print(type(exc).__name__, exc)\n", encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(program)], cwd=workspace,
            capture_output=True, text=True, timeout=60)
        return done.stdout.strip() + done.stderr[-300:]

    def test_the_workspace_is_its_own(self):
        self.assertEqual(self.confined(
            "open('a.txt', 'w').write('x')\nos.mkdir('d')\n"
            "os.rename('a.txt', 'd/b.txt')\nos.listdir('.')\n"
            "assert open('d/b.txt').read() == 'x'\nos.remove('d/b.txt')\n"
            "import http.client"), "allowed")

    def test_every_way_out_is_refused(self):
        (self.folder / "work.txt").write_text("beside", encoding="utf-8")
        ways = {
            "read": "open(HOST + '/secret.txt')",
            "read low": "os.open(HOST + '/secret.txt', os.O_RDONLY)",
            "dots": "open('../secret.txt')",
            "write": "open(HOST + '/new.txt', 'w')",
            "write low": "os.open('../new.txt', os.O_WRONLY | os.O_CREAT)",
            "write image": "open(service.__file__, 'a')",
            "write image low": "os.open(service.__file__, os.O_WRONLY)",
            "sibling": "open('../work.txt')",
            "write sibling": "open('../work.txt', 'w')",
            "list": "os.listdir(HOST)", "scan": "os.scandir('..')",
            "delete": "os.remove(HOST + '/secret.txt')",
            "move out": "open('m', 'w').close()\nos.rename('m', '../m')",
            "folder": "os.mkdir('../made')",
            "shell": "os.system('echo hi')",
            "process": "import subprocess\n"
                       "subprocess.run([sys.executable, '-c', '1'])",
            "native": "import ctypes", "database":
                "import sqlite3\nsqlite3.connect(HOST + '/x.db')",
            "listen": "socket.socket().bind(('127.0.0.1', 0))",
            "datagram": "socket.socket(socket.AF_INET, socket.SOCK_DGRAM)"
                        ".sendto(b'x', ('127.0.0.1', 9))",
            "connect": "socket.create_connection(('127.0.0.1', 9))"}
        for name, body in ways.items():
            with self.subTest(name):
                self.assertRegex(self.confined(body),
                                 r"^PermissionError container: .*refused$")
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         ["image", "secret.txt", "work", "work.txt"])
        self.assertEqual((self.folder / "work.txt").read_text(), "beside")

    @unittest.skipIf(sys.platform == "win32", "links need a privilege there")
    def test_a_link_out_of_the_workspace_is_followed_and_refused(self):
        (self.folder / "work").mkdir()
        (self.folder / "work" / "link").symlink_to(self.folder / "secret.txt")
        self.assertIn("read outside", self.confined("open('link')"))

    def test_only_a_named_address_can_be_reached(self):
        with socket.create_server(("127.0.0.1", 0)) as one, \
                socket.create_server(("127.0.0.1", 0)) as two:
            allowed = f"[('127.0.0.1', {one.getsockname()[1]})]"
            for server, expected in ((one, "allowed"),
                                     (two, "PermissionError container: "
                                      "connection outside its network "
                                      "refused")):
                self.assertEqual(self.confined(
                    f"socket.create_connection(('127.0.0.1', "
                    f"{server.getsockname()[1]})).close()", allowed), expected)

    def plane(self) -> dh.ControlPlane:
        log = dh.PermanentLog(self.folder / "log.db")
        cluster = dh.RedisCluster()
        keeper = dh.StateKeeper(log, cluster)
        bus = dh.Bus(log, keeper)
        control = dh.ControlPlane(self.folder, bus, log, {})
        for stop in (log.close, cluster.stop, keeper.client.close,
                     bus.server.stop, control.stop):
            self.addCleanup(stop)
        return control

    def test_an_image_runs_only_as_it_was_built(self):
        control = self.plane()
        with self.assertRaises((dh.Refused, FileNotFoundError)):
            control.launch("p", "Probe", "marketing")
        control.build_image("Probe")
        (control.image_path("Probe") / "extra.py").write_text("")
        with self.assertRaisesRegex(dh.Refused, "not the one that was built"):
            control.launch("p", "Probe", "marketing")
        self.assertEqual(control.log.rows("started"), [])

    def test_an_image_holds_one_agent(self):
        control = self.plane()
        control.build_image("Probe")
        control.launch("p", "Probe", "marketing")
        control.wait_ready(["p"])
        control.containers["p"].config["agent"] = "Payment Rail"
        control._kill(control.containers["p"])
        control._start(control.containers["p"])
        with self.assertRaisesRegex(
                dh.HousingError, "this image holds Probe, not Payment Rail"):
            control.wait_ready(["p"], timeout=30)

    def test_a_container_that_ends_is_started_again(self):
        control = self.plane()
        control.build_image("Probe")
        control.launch("p", "Probe", "marketing")
        control.wait_ready(["p"])
        control.watcher.start()
        first = control.containers["p"].process
        first.kill()
        deadline = time.monotonic() + 30
        while len(control.containers["p"].pids) < 2:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        control.wait_ready(["p"])
        self.assertIsNot(control.containers["p"].process, first)
        self.assertEqual(control.restarts, ["p"])
        control.replace("p", since=0.0)
        self.assertEqual(control.replacements, [],
                         "one that has just come back is not replaced again")


# ---------------------------------------------------------------------------
# The work itself
# ---------------------------------------------------------------------------

class TestTheDesigns(unittest.TestCase):
    def test_every_house_passes_the_validator(self):
        for house in sv.lay_out(24, 3):
            with self.subTest(house["id"]):
                parts = sv.from_glb(sv.to_glb(sv.build_house(house)))
                self.assertEqual(sv.validate_house(house, parts), [])

    def test_the_validator_names_what_is_wrong(self):
        house = HOUSES[0]

        def wrong(change) -> str:
            parts = sv.from_glb(sv.to_glb(sv.build_house(house)))
            return "; ".join(sv.validate_house(house, change(parts)))

        def hole(parts):
            parts[0]["faces"].pop()
            return parts

        def flipped(parts):
            parts[0]["faces"] = [f[::-1] for f in parts[0]["faces"]]
            return parts

        def shifted(parts, dx=0.0, dz=1.0):
            parts[0]["vertices"] = [(x + dx, y, z * dz)
                                    for x, y, z in parts[0]["vertices"]]
            return parts

        for change, words in (
                (hole, "walls is not a closed solid"),
                (flipped, "walls is inside out"),
                (lambda p: [q for q in p if q["name"] != "door"], "no door"),
                (lambda p: p[1:], "no single wall solid"),
                (lambda p: shifted(p, dx=9), "layout's footprint"),
                (lambda p: shifted(p, dx=9), "inside a setback"),
                (lambda p: shifted(p, dz=2), "layout's floors"),
                (lambda p: shifted(p, dz=2), "higher than 12.5 m")):
            with self.subTest(words):
                self.assertIn(words, wrong(change))

    def test_volumes_are_the_solids_own(self):
        self.assertAlmostEqual(sv.volume(sv.box("b", "#000000", 1, 2, 3, 4, 5,
                                                6)), 120)
        self.assertAlmostEqual(sv.volume(sv.gable("g", "#000000", 0, 0, 0, 4,
                                                  6, 2)), 24)

    def test_a_damaged_glb_is_refused(self):
        raw = sv.to_glb([sv.box("b", "#102030", 0, 0, 0, 1, 1, 1)])
        self.assertEqual(sv.from_glb(raw)[0]["color"], "#102030")
        for bad in (b"", raw[:-1], b"XXXX" + raw[4:]):
            with self.assertRaises(ValueError):
                sv.from_glb(bad)

    def test_culling_changes_the_work_and_not_the_picture(self):
        parts = sv.grounds(HOUSES[:2]) + sv.build_house(HOUSES[0])
        scene = sv.Scene(parts, 120, 68)
        total = 0
        for index in range(sv.SHARDS):
            quick, drawn = scene.shard(index)
            slow, all_ = scene.shard(index, cull=False)
            self.assertEqual(quick, slow)
            self.assertEqual(all_, len(scene.triangles))
            total += drawn
        self.assertLess(total, len(scene.triangles) * sv.SHARDS / 2)

    def test_losing_a_render_node_moves_only_its_shards(self):
        keys = [f"shard-{n}" for n in range(200)]
        before = {k: sv.closest(k, sv.RENDER_NODES) for k in keys}
        left = [n for n in sv.RENDER_NODES if n != "render-3"]
        for key in keys:
            after = sv.closest(key, left)
            if before[key] != "render-3":
                self.assertEqual(after, before[key])
        self.assertIn("render-3", before.values())


class TestTheFrames(unittest.TestCase):
    def test_a_cantilever_and_a_built_in_beam_match_theory(self):
        ei = sv.STEEL_E * sv.SECTIONS["IPE300"][2] * 1e-8
        tip = sv.frame([(0, 0), (4, 0)], [(0, 1, 0.0)], (0, 1, 2),
                       {1: (0, -10)}, "IPE300")
        self.assertAlmostEqual(tip["moved"][4], -10 * 4 ** 3 / (3 * ei))
        beam = sv.frame([(0, 0), (3, 0), (6, 0)],
                        [(0, 1, 12.0), (1, 2, 12.0)], (0, 1, 2, 6, 7, 8), {},
                        "IPE300")
        self.assertAlmostEqual(beam["ends"][0][2], 12 * 36 / 12)
        self.assertAlmostEqual(abs(beam["ends"][0][5]), 12 * 36 / 24)
        self.assertAlmostEqual(beam["moved"][4], -12 * 6 ** 4 / (384 * ei))

    def test_the_houses_match_opensees(self):
        """Sway in mm and strength from OpenSeesPy 3.7.1, same frames."""
        for house, section, sway, strength in zip(
                HOUSES, ("IPE360", "IPE400", "IPE400", "IPE360", "IPE360",
                         "IPE400"),
                (36.9, 14.4, 4.7, 36.3, 19.1, 4.7),
                (1.362, 1.039, 0.788, 1.332, 1.160, 0.788)):
            with self.subTest(house["id"]):
                self.assertEqual(sv.lightest(house, None), section)
                found = sv.analyse(house, section)
                self.assertAlmostEqual(found["sway_mm"], sway, places=1)
                self.assertAlmostEqual(found["strength"], strength, places=3)

    def test_a_frame_with_no_support_is_refused(self):
        with self.assertRaisesRegex(ValueError, "mechanism"):
            sv.frame([(0, 0), (4, 0)], [(0, 1, 1.0)], (), {}, "IPE300")

    def test_the_next_section_is_always_heavier(self):
        house, tried = HOUSES[0], []
        with self.assertRaisesRegex(ValueError, "heavy enough"):
            while True:
                tried.append(sv.lightest(house, tried[-1] if tried else None))
        masses = [sv.SECTIONS[t][0] for t in tried]
        self.assertEqual(masses, sorted(set(masses)))


class TestSalesAndMoney(unittest.TestCase):
    def test_leads_get_one_home_each_within_their_means(self):
        leads = dh.brief_for(9)["leads"]
        sold = sv.match_leads(leads, HOUSES)
        by_id = {lead["id"]: lead for lead in leads}
        homes = {h["id"]: h for h in HOUSES}
        self.assertTrue(sold)
        self.assertEqual(len({s["house"] for s in sold}), len(sold))
        for s in sold:
            self.assertLessEqual(s["price"], by_id[s["lead"]]["budget"])
            self.assertGreaterEqual(homes[s["house"]]["bedrooms"],
                                    by_id[s["lead"]]["bedrooms"])
        self.assertEqual([s["score"] for s in sold],
                         sorted((s["score"] for s in sold), reverse=True))

    def test_a_payment_posts_once(self):
        one = {"key": "k", "payer": "L1", "house": "H1", "amount": 500}
        done = sv.take_payments([one, one, {**one, "amount": 501},
                                 {**one, "key": "z", "amount": 0},
                                 {**one, "key": "b", "amount": True}])
        self.assertEqual([o["status"] for o in done["outcomes"]],
                         ["posted", "repeat", "refused", "refused", "refused"])
        self.assertEqual([e["amount"] for e in done["ledger"]], [-500, 500])

    def test_anomalies_are_judged_against_their_own_kind(self):
        events = [{"id": f"a{n}", "kind": "a", "value": 100 + n % 5}
                  for n in range(20)]
        events += [{"id": f"b{n}", "kind": "b", "value": 9000 + n % 7}
                   for n in range(20)]
        self.assertEqual(sv.anomalies(events), [])
        events[3] = {"id": "odd", "kind": "a", "value": 9000}
        self.assertEqual(sv.anomalies(events), ["odd"])


@unittest.skipUnless(shutil.which("nats-server"), "nats-server not installed")
class TestTheRealNatsServer(_Folder):
    """The agents' client, against the server it imitates."""

    def test_our_client_is_served_and_refused_alike(self):
        config = self.folder / "nats.conf"
        config.write_text(
            'port: -1\nports_file_dir: "' + self.folder.as_posix() + '"\n'
            'authorization { users = [{user: w, password: p, permissions: {'
            'publish: ["a.supervisor.result.w"], '
            'subscribe: ["a.supervisor.>"]}}] }')
        server = subprocess.Popen(["nats-server", "-c", str(config)],
                                  stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 20
            while not (found := list(self.folder.glob("*.ports"))):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)
            url = json.loads(found[0].read_text())["nats"][0]
            address = ("127.0.0.1", int(url.rsplit(":", 1)[1]))
            client = sv.NatsClient(address, "w", "p")
            client.subscribe("a.supervisor.>")
            client.publish("a.supervisor.result.w", {"n": 1})
            self.assertEqual(client.next(5),
                             ("a.supervisor.result.w", {"n": 1}))
            client.publish("b.x", {})
            client.flush()
            self.assertEqual(client.errors, [
                'Permissions Violation for Publish to "b.x"'])
            client.close()
            with self.assertRaisesRegex(sv.BusClosed,
                                        "Authorization Violation"):
                sv.NatsClient(address, "w", "no")
        finally:
            server.terminate()
            server.wait(timeout=20)


if __name__ == "__main__":
    unittest.main()
