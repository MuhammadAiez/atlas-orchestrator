"""The Nexus Play Entertainment Graph, rule by rule.

The run holds 52 outcomes. These tests reach each mechanism directly, so a
mechanism that stopped working fails here by name, and they run the agents'
modules in Node.js too, so the sandbox is not the only judge of them.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from atlas import wasm
from atlas.systems import nexus_play_entertainment_graph as nx

NODE = shutil.which("node")


class _App(unittest.TestCase):
    """A fresh app per test, closed afterwards."""

    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.app = nx.NexusPlay(self.folder)

    def tearDown(self) -> None:
        self.app.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def install(self, manifest: nx.Manifest, module: bytes) -> nx.HostedAgent:
        return self.app.runtime.install(manifest, module)

    def player(self, name: str = "ada") -> nx.Player:
        return self.app.player(name, nx.SKILLS["ada"])

    def to_room(self, player: nx.Player) -> None:
        player.start()
        while player.node and player.node["kind"] != "room":
            player.submit(player.signed(player.node["id"], 90))


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds(self):
        folder = Path(tempfile.mkdtemp())
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = nx.main(["--workspace", str(folder)])
            self.assertEqual(code, 0, out.getvalue()[-2000:])
            self.assertIn("all 52 blueprint outcomes held", out.getvalue())
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_the_blueprint_lists_without_running(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(nx.main(["--blueprint"]), 0)
        self.assertIn("the third solved puzzle opens the vault", out.getvalue())
        self.assertNotIn("[ok", out.getvalue())


class TestRuleOneTheSandbox(_App):
    def test_an_agent_that_never_returns_stops_at_its_fuel(self):
        spinner = self.install(nx.SPINNER_BOT, nx.spinner_bot())
        outcome = self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, 1)[0]
        self.assertEqual(outcome["status"], "trapped")
        self.assertEqual(outcome["reason"], "out of fuel")
        self.assertEqual(spinner.fuel_used, [nx.EVENT_FUEL])

    def test_each_delivery_gets_fresh_fuel_and_no_more(self):
        spinner = self.install(nx.SPINNER_BOT, nx.spinner_bot())
        for _ in range(3):
            self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, 1)
        self.assertEqual(spinner.fuel_used, [nx.EVENT_FUEL] * 3)
        self.assertEqual(spinner.instance.burned, 3 * nx.EVENT_FUEL)

    def test_a_trapped_delivery_changes_nothing(self):
        self.install(nx.SPINNER_BOT, nx.spinner_bot())
        outcome = self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, 1)[0]
        self.assertEqual(outcome["discarded"], 1)
        self.assertEqual(self.app.log.rows("agent_reward"), [])

    def test_a_module_with_a_start_function_is_refused(self):
        module = nx.hint_bot()
        start = wasm.section(8, wasm.uleb(4))
        with self.assertRaises(nx.Rejected) as caught:
            self.install(nx.HINT_BOT, module + start)
        self.assertIn("section", caught.exception.reason)

    def test_an_agent_importing_wasi_is_refused(self):
        manifest, module = nx.hostile_modules()["wasi_bot"]
        with self.assertRaises(nx.Rejected) as caught:
            self.install(manifest, module)
        self.assertTrue(caught.exception.reason.startswith(
            "it imports wasi_snapshot_preview1.fd_write"))

    def test_nothing_runs_without_an_event(self):
        hint = self.install(nx.HINT_BOT, nx.hint_bot())
        self.app.clock.advance(nx.DAY)
        self.assertEqual(hint.instance.burned, 0)
        self.assertEqual(hint.deliveries, 0)


class TestRuleTwoScopes(_App):
    def test_an_import_outside_the_declared_scopes_is_refused(self):
        manifest, module = nx.hostile_modules()["greedy_bot"]
        with self.assertRaises(nx.Rejected) as caught:
            self.install(manifest, module)
        self.assertEqual(caught.exception.reason,
                         "it imports nexus.unlock_node; the host offers only "
                         "nexus.emit_reward")

    def test_a_scope_declared_and_never_used_is_refused(self):
        manifest, module = nx.hostile_modules()["overreach_bot"]
        with self.assertRaises(nx.Rejected) as caught:
            self.install(manifest, module)
        self.assertTrue(caught.exception.reason.startswith("least privilege"))

    def test_an_unknown_scope_is_refused(self):
        manifest, module = nx.hostile_modules()["admin_bot"]
        with self.assertRaises(nx.Rejected):
            self.install(manifest, module)

    def test_each_refusal_is_logged(self):
        for manifest, module in nx.hostile_modules().values():
            with self.assertRaises(nx.Rejected):
                self.install(manifest, module)
        self.assertEqual(
            sorted(e["agent"] for e in self.app.log.rows("agent_refused")),
            sorted(nx.hostile_modules()))

    def test_the_offer_is_exactly_the_declared_scopes(self):
        self.assertEqual(set(nx.offered_for(("emit_reward",))),
                         {"nexus.emit_reward"})
        self.assertEqual(len(nx.offered_for(nx.SCOPES)), len(nx.SCOPES))

    def test_unlock_reaches_only_the_rooms_reward_edges(self):
        self.install(nx.ROGUE_UNLOCKER, nx.rogue_unlocker())
        outcome = self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, 1)[0]
        self.assertEqual(outcome["status"], "trapped")
        self.assertIn("reward edges", outcome["reason"])
        self.assertEqual(self.app.log.rows("node_unlocked"), [])

    def test_the_third_solve_opens_the_vault(self):
        self.install(nx.HINT_BOT, nx.hint_bot())
        for count in (1, 2):
            self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, count)
            self.assertTrue(self.app.graph.nodes[nx.VAULT].locked)
        self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, 3)
        self.assertFalse(self.app.graph.nodes[nx.VAULT].locked)
        self.assertIn(nx.VAULT, [e.dst for e in
                                 self.app.graph.next_edges(nx.SIGNAL_ROOM)])

    def test_trigger_reaches_one_level_only(self):
        self.install(nx.HINT_BOT, nx.hint_bot())
        self.install(nx.CHEER_BOT, nx.cheer_bot())
        outcomes = self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.CHEER, 0)
        relayed = outcomes[1]["effects"][0]
        self.assertTrue(relayed["delivered"])
        self.assertEqual(relayed["outcome"]["agent"], "hint_bot")
        cheer = self.app.runtime.rooms[nx.SIGNAL_ROOM][1]
        self.assertEqual(
            self.app.runtime._apply(cheer, "trigger", (0, nx.ASK), 1),
            {"effect": "trigger", "delivered": False})


class TestRuleThreeSignedResults(_App):
    def test_a_valid_result_advances(self):
        ada = self.player()
        ada.start()
        status, body = ada.submit(ada.signed(nx.LANTERN, 90))
        self.assertEqual(status, 200)
        self.assertIn(body["node"]["id"], (nx.GEARS, nx.TILES))

    def test_a_forged_result_moves_nothing(self):
        ada = self.player()
        ada.start()
        result = ada.signed(nx.LANTERN, 40)
        result["payload"]["score"] = 90
        self.assertEqual(ada.submit(result)[0], 409)
        session = self.app.orchestrator.sessions[ada.session]
        self.assertEqual((session.current, session.path),
                         (nx.LANTERN, [nx.LANTERN]))
        self.assertEqual(self.app.log.rows("node_completed"), [])

    def test_replay_wrong_node_and_bad_score_are_refused(self):
        ada = self.player()
        ada.start()
        first = ada.signed(nx.LANTERN, 90)
        ada.submit(first)
        current = self.app.orchestrator.sessions[ada.session].current
        for result in (ada.signed(current, 90,
                                  nonce=first["payload"]["nonce"]),
                       ada.signed(nx.FINALE, 90),
                       ada.signed(current, 101),
                       ada.signed(current, True)):
            with self.subTest(result["payload"]):
                self.assertEqual(ada.submit(result)[0], 409)
        self.assertEqual(self.app.orchestrator.sessions[ada.session].current,
                         current)

    def test_a_failed_activity_ends_the_session(self):
        ada = self.player()
        ada.start()
        status, body = ada.submit(ada.signed(nx.LANTERN, 10))
        self.assertEqual((status, body["ended"]), (200, True))

    def test_the_room_hands_over_signed_modules_and_a_token(self):
        self.install(nx.HINT_BOT, nx.hint_bot())
        ada = self.player()
        self.to_room(ada)
        self.assertEqual(ada.verified, ["hint_bot"])
        self.assertTrue(ada.room_token)

    def test_the_client_refuses_an_altered_module(self):
        hint = self.install(nx.HINT_BOT, nx.hint_bot())
        ada = self.player()
        altered = bytearray(hint.module)
        altered[20] ^= 0x01
        ada.receive_agents([{"name": "x", "signature": hint.signature,
                             "wasm": base64.b64encode(bytes(altered))
                             .decode()}])
        self.assertEqual((ada.verified, ada.refused_modules), ([], ["x"]))


class TestRuleFourTheEdge(_App):
    def post(self, token: str) -> int:
        return nx.http("POST", self.app.edge.url + "/v1/sessions", {},
                       {"Authorization": "Bearer " + token})[0]

    def test_only_a_valid_hs256_token_passes(self):
        now = self.app.clock.now()
        claims = {"iss": nx.ISSUER, "aud": nx.API_AUDIENCE, "sub": "eve",
                  "exp": now + 60}
        key = self.app.api_key
        cases = {
            "valid": (nx.jwt_encode(claims, key), 200),
            "none": (nx.jwt_encode(claims, b"", {"alg": "none"}), 401),
            "hs512": (nx.jwt_encode(claims, key, {"alg": "HS512"}), 401),
            "forged": (nx.jwt_encode(claims, b"guess"), 401),
            "expired": (nx.jwt_encode({**claims, "exp": now}, key), 401),
            "audience": (nx.jwt_encode({**claims, "aud": "x"}, key), 401),
            "issuer": (nx.jwt_encode({**claims, "iss": "x"}, key), 401),
            "garbage": ("a.b.c", 401),
        }
        for name, (token, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.post(token), expected)

    def test_a_burst_is_limited_and_refills(self):
        token = self.app.token("flood")
        statuses = [self.post(token) for _ in range(10)]
        self.assertEqual(statuses, [200] * 8 + [429] * 2)
        self.app.clock.advance(0.5)
        self.assertEqual(self.post(token), 200)
        self.assertEqual(self.post(token), 429)

    def test_the_limit_is_per_subject(self):
        flood = self.app.token("flood")
        for _ in range(9):
            self.post(flood)
        self.assertEqual(self.post(self.app.token("calm")), 200)

    def test_retry_after_is_sent(self):
        token = self.app.token("flood")
        for _ in range(8):
            self.post(token)
        status, _, headers = nx.http(
            "POST", self.app.edge.url + "/v1/sessions", {},
            {"Authorization": "Bearer " + token})
        self.assertEqual((status, headers.get("Retry-After")), (429, "1"))

    def test_rooms_take_their_own_token_only(self):
        self.install(nx.HINT_BOT, nx.hint_bot())
        ada = self.player()
        self.to_room(ada)
        self.assertEqual(ada.room(nx.SIGNAL_ROOM, "join", {})[0], 200)
        self.assertEqual(ada.room(nx.SIGNAL_ROOM + 1, "join", {})[0], 403)
        self.assertEqual(ada.room(nx.SIGNAL_ROOM, "join", {},
                                  token=ada.token)[0], 401)
        self.app.clock.advance(self.app.realtime.ttl + 1)
        self.assertEqual(ada.room(nx.SIGNAL_ROOM, "join", {})[0], 401)

    def test_events_need_membership(self):
        self.install(nx.HINT_BOT, nx.hint_bot())
        ada = self.player()
        self.to_room(ada)
        status, _ = ada.room(nx.SIGNAL_ROOM, "events",
                             {"kind": nx.SOLVED, "value": 1})
        self.assertEqual(status, 403)


class TestRuleFiveTheEventLog(_App):
    def test_publish_logs_before_subscribers_see_it(self):
        seen = []
        self.app.bus.subscribe(
            lambda event: seen.append(len(self.app.log.rows())))
        self.app.bus.publish("agent_reward", agent="a", room=4, points=1)
        self.assertEqual(seen, [1])

    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(nx.Rejected):
            self.app.bus.publish("free_coins", amount=10)

    def test_the_chain_finds_an_edited_row(self):
        for n in range(5):
            self.app.bus.publish("agent_reward", agent="a", room=4, points=n)
        self.assertIsNone(self.app.log.verify())
        self.app.log.db.execute(
            "UPDATE events SET data = '{}' WHERE seq = 3")
        self.assertEqual(self.app.log.verify(), 3)

    def test_the_chain_finds_a_deleted_row(self):
        for n in range(5):
            self.app.bus.publish("agent_reward", agent="a", room=4, points=n)
        self.app.log.db.execute("DELETE FROM events WHERE seq = 2")
        self.assertEqual(self.app.log.verify(), 3)

    def _played(self) -> None:
        for name in ("bo", "cy", "di"):
            for n in range(3):
                player = self.app.player(f"{name}{n}", nx.SKILLS[name])
                player.start()
                while player.node is not None:
                    player.play()

    def test_retraining_reads_only_the_log(self):
        self._played()
        edges = sorted(self.app.graph.weights())
        first = nx.MlService().retrain(self.app.log, edges)
        for edge in self.app.graph.edges:
            edge.weight = 123.0
        self.assertEqual(nx.MlService().retrain(self.app.log, edges).digest,
                         first.digest)

    def test_a_tampered_log_is_not_trained_on(self):
        self._played()
        self.app.log.db.execute("UPDATE events SET at = at + 1 WHERE seq = 4")
        with self.assertRaises(nx.Rejected):
            self.app.ml.retrain(self.app.log, sorted(self.app.graph.weights()))

    def test_nightly_reweights_once_a_day(self):
        self._played()
        before = self.app.graph.weights()
        self.assertIsNotNone(self.app.ml.nightly(
            self.app.log, self.app.bus, self.app.graph, self.app.clock))
        self.assertNotEqual(self.app.graph.weights(), before)
        self.assertIsNone(self.app.ml.nightly(
            self.app.log, self.app.bus, self.app.graph, self.app.clock))
        self.app.clock.advance(nx.DAY)
        self.assertIsNotNone(self.app.ml.nightly(
            self.app.log, self.app.bus, self.app.graph, self.app.clock))


class TestRuleSixPurchases(_App):
    def setUp(self) -> None:
        super().setUp()
        self.install(nx.HINT_BOT, nx.hint_bot())
        self.install(nx.CHEER_BOT, nx.cheer_bot())
        self.ada = self.player()
        self.to_room(self.ada)
        self.ada.room(nx.SIGNAL_ROOM, "join", {})

    def offer(self) -> None:
        self.ada.room(nx.SIGNAL_ROOM, "events", {"kind": nx.ASK, "value": 0})

    def buy(self, **changes) -> tuple[int, dict]:
        body = {"offered_by": "hint_bot", "item": "hint-pack",
                "price_cents": 199, "room": nx.SIGNAL_ROOM, **changes}
        return self.ada.buy(body)

    def test_the_split_is_seventy_thirty_and_sums(self):
        self.assertEqual(nx.split(199), (139, 60))
        self.assertEqual(nx.split(100), (70, 30))
        for price in range(1, 3000):
            developer, platform = nx.split(price)
            self.assertEqual(developer + platform, price)
            self.assertLessEqual(abs(developer - price * 0.7), 1)

    def test_a_purchase_needs_the_agents_offer_first(self):
        self.assertEqual(self.buy()[0], 409)
        self.offer()
        status, receipt = self.buy()
        self.assertEqual(status, 200)
        self.assertEqual((receipt["developer_cents"],
                          receipt["platform_cents"]), (139, 60))

    def test_the_offer_must_match(self):
        self.offer()
        for changes in ({"price_cents": 99}, {"item": "gold"},
                        {"offered_by": "cheer_bot"}, {"price_cents": 0},
                        {"room": nx.VAULT}):
            with self.subTest(changes):
                self.assertEqual(self.buy(**changes)[0], 409)
        self.assertEqual(self.app.log.rows("purchase"), [])

    def test_the_ledger_balances_and_finds_tampering(self):
        self.offer()
        self.buy()
        self.buy()
        balances = self.app.ledger.balances()
        self.assertEqual(balances["developer:lumen-labs"], 278)
        self.assertEqual(sum(balances.values()), 0)
        self.assertIsNone(self.app.ledger.verify())
        self.app.log.db.execute(
            "UPDATE ledger SET amount = 150 WHERE seq = 2")
        self.assertEqual(self.app.ledger.verify(), 2)

    def test_an_unbalanced_transaction_is_found(self):
        self.app.ledger.record_purchase("t1", "ada", "dev", 100)
        rows = self.app.log.db.execute(
            "SELECT seq, txn, account, amount FROM ledger").fetchall()
        self.app.log.db.execute("DELETE FROM ledger")
        prev = nx.GENESIS
        for seq, txn, account, amount in rows:
            amount = 80 if account == "developer:dev" else amount
            digest = hashlib.sha256(
                f"{seq}|{txn}|{account}|{amount}|{prev}".encode()).hexdigest()
            self.app.log.db.execute(
                "INSERT INTO ledger VALUES (?, ?, ?, ?, ?, ?)",
                (seq, txn, account, amount, prev, digest))
            prev = digest
        self.assertEqual(self.app.ledger.verify(), 1)


class TestRuleSevenCarbon(_App):
    def test_the_lowest_intensity_wins(self):
        choice = self.app.scheduler.pick()
        self.assertEqual((choice.region, choice.intensity),
                         ("eu-north", 41.0))

    def test_the_choice_follows_the_grid(self):
        self.app.clock.advance(3 * 3600)
        self.assertEqual(self.app.scheduler.pick().region, "us-east")

    def test_an_unreadable_zone_is_skipped(self):
        self.app.carbon.down.add("SE")
        choice = self.app.scheduler.pick()
        self.assertEqual(choice.region, "eu-west")
        self.assertIsNone(choice.considered["eu-north"])
        self.assertFalse(choice.carbon_unknown)

    def test_with_nothing_readable_home_is_flagged(self):
        self.app.carbon.down.update(nx.REGIONS.values())
        choice = self.app.scheduler.pick()
        self.assertEqual((choice.region, choice.carbon_unknown),
                         ("eu-west", True))

    def test_a_wrong_token_reads_nothing(self):
        scheduler = nx.CarbonScheduler(self.app.carbon.url, "wrong",
                                       nx.REGIONS, "eu-west")
        self.assertTrue(scheduler.pick().carbon_unknown)

    def test_each_session_records_its_region(self):
        ada = self.player()
        ada.start()
        event = self.app.log.rows("region_selected")[-1]
        self.assertEqual(event["region"], "eu-north")
        self.assertEqual(
            self.app.orchestrator.sessions[ada.session].region.region,
            "eu-north")


class TestRuleEightTheMark(_App):
    def certify(self, manifest, module) -> nx.Certificate:
        return self.app.board.certify(
            manifest, module, nx.sign_wasm(self.app.wasm_key, module))

    def test_certification_grants_the_exact_sub_mark(self):
        certificate = self.certify(nx.HINT_BOT, nx.hint_bot())
        self.assertEqual(certificate.mark, "Nexus Play Certified: hint_bot")

    def test_a_module_that_traps_is_refused(self):
        with self.assertRaises(nx.Rejected) as caught:
            self.certify(nx.SPINNER_BOT, nx.spinner_bot())
        self.assertIn("trapped", caught.exception.reason)
        self.assertNotIn("spinner_bot", self.app.board.certificates)

    def test_an_unsigned_module_is_refused(self):
        with self.assertRaises(nx.Rejected):
            self.app.board.certify(nx.HINT_BOT, nx.hint_bot(), "0" * 64)

    def test_the_mark_needs_its_certificate_and_its_module(self):
        module = nx.hint_bot()
        digest = hashlib.sha256(module).hexdigest()
        board = self.app.board
        with self.assertRaises(nx.Rejected):
            board.check_branding("hint_bot", digest, nx.UNLOCK_TEXT)
        self.certify(nx.HINT_BOT, module)
        board.check_branding("hint_bot", digest, nx.UNLOCK_TEXT)
        with self.assertRaises(nx.Rejected):
            board.check_branding("hint_bot", "0" * 64, nx.UNLOCK_TEXT)

    def test_only_its_own_mark_in_its_own_form(self):
        module = nx.hint_bot()
        self.certify(nx.HINT_BOT, module)
        digest = hashlib.sha256(module).hexdigest()
        for text in ("Nexus Play Certified: cheer_bot",
                     "nexus play certified!",
                     "Nexus Play Certified: hint_bot2"):
            with self.subTest(text):
                with self.assertRaises(nx.Rejected):
                    self.app.board.check_branding("hint_bot", digest, text)
        self.app.board.check_branding("hint_bot", digest, "plain words")

    def test_an_uncertified_message_never_reaches_the_room(self):
        self.install(nx.MIMIC_BOT, nx.mimic_bot())
        self.app.runtime.deliver(nx.SIGNAL_ROOM, nx.SOLVED, 1)
        self.assertEqual(self.app.log.rows("room_message"), [])
        self.assertEqual(len(self.app.log.rows("brand_refused")), 1)


@unittest.skipUnless(NODE, "Node.js is not installed")
class TestNodeRunsTheAgents(unittest.TestCase):
    """V8 validates each module and makes the same host calls."""

    SCRIPT = (
        "const b=require('fs').readFileSync(process.argv[1]);"
        "const events=JSON.parse(process.argv[2]);const calls=[];let mem;"
        "const rec=n=>(...a)=>{calls.push([n,...a]);"
        "return n==='node_unlocked'?0:undefined;};"
        "const nexus={node_unlocked:rec('node_unlocked'),"
        "emit_reward:rec('emit_reward'),unlock_node:rec('unlock_node'),"
        "trigger_agent:rec('trigger_agent'),"
        "send_room_message:(p,l)=>calls.push(['send_room_message',"
        "Buffer.from(mem.buffer,p,l).toString()])};"
        "WebAssembly.instantiate(b,{nexus}).then(({instance})=>{"
        "mem=instance.exports.memory;"
        "for(const [k,v] of events)instance.exports.on_event(k,v);"
        "console.log(JSON.stringify(calls));});")

    def python_calls(self, manifest, module, events):
        calls = []

        def rec(name):
            def call(*args):
                calls.append([name, *args])
                return [0] if name == "node_unlocked" else []
            return call

        decoded = wasm.WasmModule.decode(module,
                                         nx.offered_for(manifest.scopes))
        host = {f"nexus.{n}": rec(n) for n in
                ("node_unlocked", "emit_reward", "unlock_node",
                 "trigger_agent")}
        holder = {}

        def message(pointer, length):
            memory = holder["instance"].memory
            calls.append(["send_room_message",
                          bytes(memory[pointer:pointer + length]).decode()])
            return []

        host["nexus.send_room_message"] = message
        instance = wasm.WasmInstance(decoded, host=host)
        holder["instance"] = instance
        for kind, value in events:
            instance.call("on_event", kind, value)
        return calls

    def node_calls(self, module, events):
        folder = Path(tempfile.mkdtemp())
        try:
            path = folder / "agent.wasm"
            path.write_bytes(module)
            out = subprocess.run(
                [NODE, "-e", self.SCRIPT, str(path), json.dumps(events)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_each_agent_agrees(self):
        events = [[nx.SOLVED, 1], [nx.SOLVED, 2], [nx.ASK, 0],
                  [nx.SOLVED, 3], [nx.CHEER, 0], [nx.SOLVED, 4], [9, 9]]
        for manifest, build in ((nx.HINT_BOT, nx.hint_bot),
                                (nx.CHEER_BOT, nx.cheer_bot),
                                (nx.MIMIC_BOT, nx.mimic_bot),
                                (nx.ROGUE_UNLOCKER, nx.rogue_unlocker)):
            with self.subTest(manifest.name):
                module = build()
                expected = self.python_calls(manifest, module, events)
                self.assertTrue(expected)
                self.assertEqual(self.node_calls(module, events), expected)

    def test_hint_bot_unlocks_on_the_third_solve_in_v8(self):
        calls = self.node_calls(nx.hint_bot(), [[nx.SOLVED, n]
                                                for n in (1, 2, 3)])
        self.assertEqual(calls[-4:], [
            ["node_unlocked", nx.VAULT], ["unlock_node", nx.VAULT],
            ["emit_reward", 50], ["send_room_message", nx.UNLOCK_TEXT]])


if __name__ == "__main__":
    unittest.main()
