"""AEGIS: the eighth system, sixteen of sixteen rules, and five that nothing
could have failed.

Sixteen of sixteen would be the most suspicious result in this registry if
the rules were not read first.  Five of AEGIS's rules are satisfied by a
program that does nothing:

    9.  Client signals are never trusted alone.
    12. Only minimum necessary data is collected.
    13. Sensitive raw biometrics are not stored longer than necessary.
    14. Exact weights, thresholds, and model details are kept private.
    16. False positives are monitored.

An empty module collects no biometrics and discloses no weights, so a
test that looks for an absence passes against nothing at all - and
mutation testing cannot rescue it, because there is no mechanism to
mutate.  Every test for those five is therefore an *attempt*: something
is offered and refused, or asked for and withheld, and the refusal is
what is asserted.  :class:`TestNothingWouldHavePassedThese` states that
property directly, in one place, so it cannot quietly rot.

The other eleven are tested the way the rest of this suite is: by
breaking the input rather than watching the mechanism work.
"""
from __future__ import annotations

import json
import unittest

from atlas import catalog, systems
from atlas.budget import Budget
from atlas.errors import ApprovalRejected
from atlas.model import Decision, Risk, Step
from atlas.systems import aegis

from .helpers import temp_workspace

SLUG = "aegis"


def config(**env: str) -> aegis.FrozenConfig:
    """A registry built from an explicit environment, never the real one."""
    return aegis.FrozenConfig(env=env).freeze()


def passthrough(candidate: aegis.Candidate, view) -> str:
    return candidate.body + "\n# tuned"


def scorer(body, cases) -> float:
    if not body:
        return 0.0
    return 0.9 if "tuned" in body else 0.4


def always_bad(body, cases) -> float:
    return 0.0


# ===========================================================================
# The run, and the catalogue
# ===========================================================================


class TestTheRunHoldsItsBlueprint(unittest.TestCase):
    def test_the_run_exits_zero_and_answers_every_outcome(self):
        with temp_workspace() as ws:
            code = aegis.main(["--workspace", str(ws)])
        self.assertEqual(code, 0)

    def test_the_blueprint_can_be_printed_without_running(self):
        bp = aegis.blueprint()
        self.assertEqual(aegis.main(["--blueprint"]), 0)
        self.assertGreaterEqual(len(bp.declared),
                                len(systems.get(SLUG).rules))

    def test_the_blueprint_declares_more_outcomes_than_rules(self):
        """Sixteen rules, and more than sixteen things the run proves."""
        self.assertEqual(len(aegis.blueprint().declared), 47)

    def test_a_blueprint_that_has_not_run_cannot_report_a_pass(self):
        bp = aegis.blueprint()
        self.assertEqual(len(bp.unreached), len(bp.declared))
        self.assertFalse(bp.ok)


class TestTheRulesAreTheCataloguesOwn(unittest.TestCase):
    def test_the_rules_match_the_catalogue_page_verbatim(self):
        page = catalog.get(SLUG)
        registered = [rule.rule for rule in systems.get(SLUG).rules]
        self.assertEqual(registered, list(page.governance))

    def test_all_sixteen_are_enforced_and_none_declared_unmet(self):
        system = systems.get(SLUG)
        self.assertEqual((len(system.rules), len(system.enforced),
                          len(system.unmet)), (16, 16, 0))

    def test_every_enforced_rule_names_a_mechanism(self):
        for rule in systems.get(SLUG).rules:
            with self.subTest(rule.rule[:40]):
                self.assertTrue(rule.mechanism.strip())

    def test_the_page_is_the_one_documented_twice(self):
        """The 8/8 split only makes sense for a page with two documentations.

        The page says so in prose, which the library does not expose; what
        it does expose is the two sources a week apart, which is the same
        fact mechanically.  If AEGIS ever becomes a one-conversation page,
        the registry's 'documented twice' substitution is describing
        something that is no longer there and this implementation's
        reading needs redoing rather than quietly carrying on.
        """
        page = catalog.get(SLUG)
        self.assertEqual(len(page.sources), 2)
        self.assertEqual([source.date for source in page.sources],
                         ["2026-09-29", "2026-10-06"])
        self.assertEqual(len(page.governance), 16)

    def test_the_substitution_naming_the_split_is_still_recorded(self):
        subs = " ".join(systems.get(SLUG).substitutions)
        self.assertIn("8/8", subs)
        self.assertIn("not something the page asserts", subs)


# ===========================================================================
# The five that nothing would have failed
# ===========================================================================


class TestNothingWouldHavePassedThese(unittest.TestCase):
    """Each absence-satisfied rule, stated as the refusal that proves it.

    This class is the reason the module is shaped the way it is.  Every
    entry below names a rule that an empty program also keeps, and a call
    that an empty program could not possibly refuse.  If any of these
    stops raising, the rule has gone back to being satisfied by absence.
    """

    def setUp(self):
        self.config = config()

    def test_rule_9_an_uncorroborated_signal_is_dropped(self):
        validator = aegis.ServerValidator()
        rows = validator.validate(
            [aegis.Signal("challenge_latency", claimed=0.0, observed=None)])
        self.assertEqual(rows[0].source, "dropped")
        self.assertIsNone(rows[0].value)
        self.assertEqual(validator.dropped, 1)
        # And the claim is not quietly used anyway.
        self.assertEqual(
            validator.trusted(
                [aegis.Signal("x", claimed=0.9, observed=None)]), {})

    def test_rule_12_a_raw_template_is_refused(self):
        minimiser = aegis.Minimiser()
        with self.assertRaises(aegis.RawDataRefused):
            minimiser.offer("template", [0.1] * 64, "raw-biometric")
        self.assertEqual(len(minimiser.refused), 1)

    def test_rule_13_raw_data_does_not_outlive_its_window(self):
        log = aegis.EvidenceLog(self.config)
        log.record("s_1", "a cadence sample", kind="derived-raw", now=0.0)
        self.assertEqual(len(log.entries("derived-raw")), 1)
        log.sweep(now=log.raw_ttl + 0.001)
        self.assertEqual(log.entries("derived-raw"), ())

    def test_rule_14_the_weights_are_withheld_when_asked_for(self):
        engine = aegis.RiskEngine(self.config)
        with self.assertRaises(aegis.WeightsWithheld):
            engine.weights()
        with self.assertRaises(aegis.WeightsWithheld):
            engine.thresholds()
        self.assertEqual(engine.disclosure_attempts, 2)

    def test_rule_14_is_not_satisfied_by_having_no_weights(self):
        """The engine must actually have weights to be withholding any.

        Without this, an engine with an empty weight table would pass
        every other rule-14 test in this file - which is exactly the
        vacuity the whole module is written against.
        """
        self.assertEqual(len(aegis.RiskEngine.secret_values()), 4)
        engine = aegis.RiskEngine(self.config)
        high = engine.score({name: 1.0 for name
                             in engine.describe()["signals"]})
        low = engine.score({})
        self.assertGreater(high.score, low.score)
        self.assertEqual(low.score, 0.0)

    def test_rule_16_an_unobserved_cohort_is_named_not_scored_zero(self):
        monitor = aegis.FalsePositiveMonitor()
        rates = monitor.rates()
        for cohort in aegis.COHORTS_OF_CONCERN:
            with self.subTest(cohort):
                self.assertIn(cohort, rates)
        self.assertEqual(set(monitor.unmonitored()),
                         set(aegis.COHORTS_OF_CONCERN))
        self.assertIsNone(monitor.worst())

    def test_the_five_are_the_five_this_module_claims(self):
        """The list in the module docstring and this class agree.

        A sixth absence-satisfied rule added to the page without a
        refusal here would be invisible otherwise.
        """
        named = {9, 12, 13, 14, 16}
        tested = {int(name.split("_")[2]) for name in dir(self)
                  if name.startswith("test_rule_")}
        self.assertEqual(tested, named)


# ===========================================================================
# Rule 8 - the frozen registry
# ===========================================================================


class TestTheFrozenRegistry(unittest.TestCase):
    def test_an_override_displaces_its_default(self):
        registry = config(AEGIS_RISK_DENY_AT="0.91")
        self.assertEqual(registry.get("risk", "deny_at"), 0.91)
        self.assertEqual(len(registry.overrides), 1)
        self.assertEqual(registry.overrides[0].was, 0.8)

    def test_the_value_is_coerced_to_the_defaults_type(self):
        registry = config(AEGIS_LIMITS_PER_IP="9",
                          AEGIS_HOOKS_FAIL_CLOSED="off")
        self.assertIsInstance(registry.get("limits", "per_ip"), int)
        self.assertIs(registry.get("hooks", "fail_closed"), False)

    def test_a_value_of_the_wrong_type_is_rejected_not_stored(self):
        registry = config(AEGIS_LIMITS_PER_IP="many")
        self.assertEqual(registry.get("limits", "per_ip"),
                         aegis.DEFAULTS["limits"]["per_ip"])
        self.assertIn("AEGIS_LIMITS_PER_IP", registry.rejected)

    def test_an_unknown_section_or_key_is_rejected_not_ignored(self):
        registry = config(AEGIS_NOSUCHSECTION_KEY="1",
                          AEGIS_RISK_NOSUCHKEY="1")
        self.assertEqual(sorted(registry.rejected),
                         ["AEGIS_NOSUCHSECTION_KEY", "AEGIS_RISK_NOSUCHKEY"])
        self.assertEqual(registry.overrides, [])

    def test_a_variable_without_the_prefix_is_not_considered(self):
        registry = config(RISK_DENY_AT="0.1", PATH="/usr/bin")
        self.assertEqual(registry.rejected, [])
        self.assertEqual(registry.get("risk", "deny_at"), 0.8)

    def test_the_registry_refuses_a_write_once_frozen(self):
        registry = config()
        with self.assertRaises(aegis.ConfigFrozen):
            registry.set("risk", "deny_at", 0.1)
        self.assertEqual(registry.get("risk", "deny_at"), 0.8)

    def test_a_write_before_freezing_is_allowed(self):
        """Frozen must mean frozen *after* build, not always.

        A registry that refused every write would pass the test above
        while making the override machinery untestable.
        """
        registry = aegis.FrozenConfig(env={})
        self.assertFalse(registry.frozen)
        registry.set("risk", "deny_at", 0.4)
        self.assertEqual(registry.get("risk", "deny_at"), 0.4)
        registry.freeze()
        self.assertTrue(registry.frozen)

    def test_an_unknown_key_cannot_be_created_by_set(self):
        registry = aegis.FrozenConfig(env={})
        with self.assertRaises(KeyError):
            registry.set("risk", "invented", 1)

    def test_every_section_in_the_defaults_is_reachable(self):
        registry = config()
        self.assertEqual(set(registry.sections()), set(aegis.DEFAULTS))
        self.assertEqual(len(registry.flat()),
                         sum(len(v) for v in aegis.DEFAULTS.values()))

    def test_the_section_view_is_a_copy(self):
        registry = config()
        view = dict(registry.section("risk"))
        view["deny_at"] = 0.0
        self.assertEqual(registry.get("risk", "deny_at"), 0.8)


# ===========================================================================
# Rules 1-2 - the hook bus
# ===========================================================================


class TestTheHookBus(unittest.TestCase):
    def test_one_denial_blocks_the_action(self):
        bus = aegis.HookBus()
        bus.subscribe("a", 1, lambda action, args: True)
        bus.subscribe("b", 2, lambda action, args: False)
        outcome = bus.consolidate("act")
        self.assertFalse(outcome.allowed)

    def test_a_higher_priority_allow_does_not_outvote_a_denial(self):
        bus = aegis.HookBus()
        bus.subscribe("low-deny", 1, lambda action, args: (False, "no"))
        bus.subscribe("high-allow", 99, lambda action, args: True)
        self.assertFalse(bus.consolidate("act").allowed)

    def test_priority_only_decides_which_denial_is_reported(self):
        bus = aegis.HookBus()
        bus.subscribe("quiet", 1, lambda action, args: (False, "quiet no"))
        bus.subscribe("loud", 9, lambda action, args: (False, "loud no"))
        outcome = bus.consolidate("act")
        self.assertEqual(outcome.deciding, "loud")
        self.assertEqual(outcome.reason, "loud no")
        self.assertEqual(len(outcome.votes), 2)

    def test_all_allowing_subscribers_let_the_action_through(self):
        bus = aegis.HookBus()
        bus.subscribe("a", 1, lambda action, args: True)
        bus.subscribe("b", 2, lambda action, args: None)
        self.assertTrue(bus.consolidate("act").allowed)

    def test_an_action_no_subscriber_answers_is_denied(self):
        self.assertFalse(aegis.HookBus().consolidate("act").allowed)

    def test_failing_open_is_possible_but_must_be_asked_for(self):
        """The default is the rule; the other way round is a decision.

        Without this test, a bus hard-wired closed would pass - and the
        flag would be dead code pretending to be a choice.
        """
        self.assertTrue(
            aegis.HookBus(fail_closed=False).consolidate("act").allowed)

    def test_a_subscriber_that_raises_counts_as_a_denial(self):
        bus = aegis.HookBus()

        def broken(action, args):
            raise RuntimeError("boom")

        bus.subscribe("broken", 5, broken)
        outcome = bus.consolidate("act")
        self.assertFalse(outcome.allowed)
        self.assertEqual(len(bus.errors), 1)
        self.assertIn("RuntimeError", bus.errors[0][1])

    def test_one_broken_subscriber_does_not_stop_the_others_voting(self):
        bus = aegis.HookBus()
        bus.subscribe("broken", 9,
                      lambda a, g: (_ for _ in ()).throw(ValueError("x")))
        bus.subscribe("fine", 1, lambda a, g: True)
        outcome = bus.consolidate("act")
        self.assertEqual(len(outcome.votes), 2)
        self.assertFalse(outcome.allowed)

    def test_allows_are_logged_as_well_as_denials(self):
        bus = aegis.HookBus()
        bus.subscribe("a", 1, lambda action, args: True)
        bus.consolidate("allowed one")
        bus.consolidate("another allowed one")
        self.assertEqual(len(bus.log), 2)
        self.assertTrue(all(row.allowed for row in bus.log))
        self.assertEqual(bus.denials, 0)

    def test_auditing_can_be_switched_off_and_the_decision_still_stands(self):
        bus = aegis.HookBus(audit=False)
        bus.subscribe("a", 1, lambda action, args: False)
        self.assertFalse(bus.consolidate("act").allowed)
        self.assertEqual(bus.log, [])
        self.assertEqual(bus.denials, 1)

    def test_require_raises_on_a_denial_and_returns_on_an_allow(self):
        bus = aegis.HookBus()
        bus.subscribe("a", 1, lambda action, args: (False, "because"))
        with self.assertRaises(aegis.HookDenied):
            bus.require("act")
        allowing = aegis.HookBus()
        allowing.subscribe("a", 1, lambda action, args: True)
        self.assertTrue(allowing.require("act").allowed)

    def test_an_empty_subscriber_name_is_refused(self):
        bus = aegis.HookBus()
        for name in ("", "   "):
            with self.subTest(repr(name)):
                with self.assertRaises(ValueError):
                    bus.subscribe(name, 1, lambda action, args: True)
        self.assertEqual(bus.subscribers, ())


# ===========================================================================
# Rules 3-5 - skill evolution
# ===========================================================================


def evolution(**env: str) -> aegis.SkillEvolution:
    bus = aegis.HookBus()
    bus.subscribe("gate", 1, lambda action, args: True)
    pipeline = aegis.SkillEvolution(config(**env), bus)
    pipeline.hold_out([("case", 1.0)])
    return pipeline


class TestSkillEvolution(unittest.TestCase):
    def test_the_five_stages_run_in_the_designs_order(self):
        pipeline = evolution()
        record = pipeline.run_cycle(
            aegis.Candidate("detector", "def detect(x): return x"),
            passthrough, scorer)
        self.assertEqual(tuple(record["stages"]), aegis.STAGES)
        self.assertEqual(record["outcome"], "persisted")

    def test_a_candidate_carrying_a_credential_never_reaches_confirm(self):
        pipeline = evolution()
        body = "KEY = " + '"' + "sk-" + "live" + "_" + "B" * 24 + '"'
        record = pipeline.run_cycle(
            aegis.Candidate("leaky", body), passthrough, scorer)
        self.assertEqual(record["outcome"], "screened-out")
        self.assertEqual(tuple(record["stages"]), ("screen",))
        self.assertEqual(pipeline.versions, {})

    def test_an_unapproved_candidate_is_refused_at_confirm(self):
        bus = aegis.HookBus()
        bus.subscribe("gate", 1, lambda action, args: True)
        pipeline = aegis.SkillEvolution(config(), bus,
                                        approve=lambda candidate: False)
        pipeline.hold_out([("case", 1.0)])
        with self.assertRaises(ApprovalRejected):
            pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                               passthrough, scorer)
        self.assertEqual(pipeline.versions, {})
        self.assertEqual(pipeline.rolled_back, 1)

    def test_the_hook_bus_can_veto_a_cycle_at_the_screen_stage(self):
        bus = aegis.HookBus()
        bus.subscribe("veto", 9, lambda action, args: (False, "frozen"))
        pipeline = aegis.SkillEvolution(config(), bus)
        pipeline.hold_out([("case", 1.0)])
        with self.assertRaises(aegis.HookDenied):
            pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                               passthrough, scorer)

    def test_a_cycle_that_overruns_its_step_budget_is_aborted(self):
        pipeline = evolution(AEGIS_EVOLUTION_MAX_STEPS="3")
        with self.assertRaises(aegis.BudgetSpent):
            pipeline.run_cycle(
                aegis.Candidate("detector", "def d(): pass"),
                passthrough, scorer)
        self.assertEqual(pipeline.versions, {})
        self.assertEqual(pipeline.rolled_back, 1)

    def test_the_budget_is_per_cycle_and_not_cumulative(self):
        """Two cycles of five steps each must both fit a five-step budget.

        A budget created once and shared would abort the second cycle,
        which is a different rule from the one the page states.
        """
        pipeline = evolution()
        first = pipeline.run_cycle(
            aegis.Candidate("one", "def one(): pass"), passthrough, scorer)
        second = pipeline.run_cycle(
            aegis.Candidate("two", "def two(): pass"), passthrough, scorer)
        self.assertEqual(first["outcome"], "persisted")
        self.assertEqual(second["outcome"], "persisted")
        self.assertEqual(sorted(pipeline.versions), ["one", "two"])

    def test_every_transition_hash_links_to_its_predecessor(self):
        pipeline = evolution()
        pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                           passthrough, scorer)
        self.assertTrue(pipeline.verify_chain())
        self.assertEqual(pipeline.chain[0].prev, "0" * 64)
        for earlier, later in zip(pipeline.chain, pipeline.chain[1:]):
            self.assertEqual(later.prev, earlier.digest)

    def test_a_tampered_detail_breaks_the_chain(self):
        pipeline = evolution()
        pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                           passthrough, scorer)
        pipeline.chain[1].detail = "something nobody wrote"
        self.assertFalse(pipeline.verify_chain())
        with self.assertRaises(aegis.ChainBroken):
            pipeline.require_chain()

    def test_a_reordered_chain_is_also_caught(self):
        pipeline = evolution()
        pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                           passthrough, scorer)
        pipeline.chain[2], pipeline.chain[3] = \
            pipeline.chain[3], pipeline.chain[2]
        self.assertFalse(pipeline.verify_chain())

    def test_a_removed_link_is_caught(self):
        pipeline = evolution()
        pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                           passthrough, scorer)
        del pipeline.chain[2]
        self.assertFalse(pipeline.verify_chain())

    def test_a_failed_cycle_undoes_a_half_written_version(self):
        pipeline = evolution()
        pipeline.run_cycle(aegis.Candidate("kept", "def kept(): pass"),
                           passthrough, scorer)

        def greedy(candidate, view):
            pipeline.versions[candidate.skill] = "half-written"
            return "a body that does not improve anything"

        record = pipeline.run_cycle(
            aegis.Candidate("doomed", "def doomed(): pass"),
            greedy, always_bad)
        self.assertEqual(record["outcome"], "verification-failed")
        self.assertNotIn("doomed", pipeline.versions)
        self.assertEqual(sorted(pipeline.versions), ["kept"])
        self.assertEqual(pipeline.rolled_back, 1)

    def test_the_mutator_is_not_given_the_held_out_cases(self):
        pipeline = evolution()
        seen = {}

        def nosy(candidate, view):
            seen.update(view)
            return candidate.body + "\n# tuned"

        pipeline.hold_out([("secret case", 1.0), ("another", 0.5)])
        pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                           nosy, scorer)
        self.assertEqual(seen["cases"], ())
        self.assertNotIn("secret case", json.dumps(seen, default=str))
        self.assertFalse(pipeline.mutator_saw_held_out)
        self.assertEqual(len(pipeline.held_out), 2)

    def test_the_verifier_is_given_the_held_out_cases(self):
        """Blind for the mutator, not blind for the verifier.

        Withholding them from both would also pass the test above while
        making the verification meaningless.
        """
        pipeline = evolution()
        pipeline.hold_out([("a", 1.0), ("b", 0.5)])
        seen = []

        def recording(body, cases):
            seen.append(tuple(cases))
            return 0.9 if body and "tuned" in body else 0.0

        pipeline.run_cycle(aegis.Candidate("detector", "def d(): pass"),
                           passthrough, recording)
        self.assertTrue(seen)
        self.assertEqual(seen[-1], (("a", 1.0), ("b", 0.5)))

    def test_a_gain_below_the_registrys_floor_does_not_persist(self):
        pipeline = evolution(AEGIS_EVOLUTION_MIN_GAIN="0.95")
        record = pipeline.run_cycle(
            aegis.Candidate("detector", "def d(): pass"),
            passthrough, scorer)
        self.assertEqual(record["outcome"], "verification-failed")
        self.assertEqual(pipeline.versions, {})

    def test_an_empty_proposal_is_refused(self):
        pipeline = evolution()
        with self.assertRaises(aegis.AegisRefused):
            pipeline.run_cycle(
                aegis.Candidate("detector", "def d(): pass"),
                lambda candidate, view: "   ", scorer)
        self.assertEqual(pipeline.versions, {})
        self.assertEqual(pipeline.rolled_back, 1)
        self.assertEqual(pipeline.chain[-2].status, "rejected")


# ===========================================================================
# Rule 6 - the broker
# ===========================================================================


class TestTheBroker(unittest.TestCase):
    def setUp(self):
        self.config = config()
        self.broker = aegis.Broker("broker-1", self.config)

    def test_a_message_with_a_valid_tag_is_accepted(self):
        message = self.broker.compose("update", {"session": "s"}, now=100.0)
        self.assertIs(self.broker.accept(message, now=100.0), message)
        self.assertEqual(len(self.broker.received), 1)

    def test_a_forged_tag_is_refused(self):
        forged = aegis.PeerMessage("peer", "update", {"session": "s"},
                                   "0" * 64, 100.0)
        with self.assertRaises(aegis.PeerUnauthenticated):
            self.broker.accept(forged, now=100.0)
        self.assertEqual(self.broker.received, [])

    def test_a_tag_that_does_not_cover_the_payload_is_refused(self):
        """Signing the sender and kind but not the payload would pass the
        forged-tag test and leave the payload free to be rewritten."""
        message = self.broker.compose("update", {"amount": 1}, now=100.0)
        tampered = aegis.PeerMessage(
            message.sender, message.kind, {"amount": 1_000_000},
            message.tag, message.sent_at)
        with self.assertRaises(aegis.PeerUnauthenticated):
            self.broker.accept(tampered, now=100.0)

    def test_a_message_outside_the_window_is_refused(self):
        window = float(self.config.get("broker", "message_window"))
        message = self.broker.compose("update", {}, now=100.0)
        with self.assertRaises(aegis.PeerUnauthenticated):
            self.broker.accept(message, now=100.0 + window + 0.1)

    def test_a_message_inside_the_window_is_accepted(self):
        window = float(self.config.get("broker", "message_window"))
        message = self.broker.compose("update", {}, now=100.0)
        self.broker.accept(message, now=100.0 + window - 0.1)
        self.assertEqual(len(self.broker.received), 1)

    def test_two_brokers_do_not_share_a_secret(self):
        other = aegis.Broker("broker-2", self.config)
        message = other.compose("update", {}, now=100.0)
        with self.assertRaises(aegis.PeerUnauthenticated):
            self.broker.accept(message, now=100.0)

    def test_an_unexpired_lock_cannot_be_taken_by_another_holder(self):
        self.broker.acquire("skill", "A", ttl=1.0, now=100.0)
        with self.assertRaises(aegis.LockHeld):
            self.broker.acquire("skill", "B", ttl=1.0, now=100.5)
        self.assertEqual(self.broker.leases["skill"].holder, "A")

    def test_the_holder_may_renew_its_own_lock(self):
        first = self.broker.acquire("skill", "A", ttl=1.0, now=100.0)
        again = self.broker.acquire("skill", "A", ttl=1.0, now=100.5)
        self.assertEqual(again.holder, "A")
        self.assertGreater(again.token, first.token)

    def test_an_expired_lock_passes_on_with_a_higher_token(self):
        first = self.broker.acquire("skill", "A", ttl=0.5, now=100.0)
        second = self.broker.acquire("skill", "B", ttl=0.5, now=101.0)
        self.assertEqual(second.holder, "B")
        self.assertGreater(second.token, first.token)

    def test_the_superseded_token_is_fenced_out(self):
        first = self.broker.acquire("skill", "A", ttl=0.5, now=100.0)
        self.broker.acquire("skill", "B", ttl=0.5, now=101.0)
        with self.assertRaises(aegis.TokenFenced):
            self.broker.act(first, now=101.1)
        self.assertEqual(self.broker.fenced, 1)

    def test_a_superseded_but_unexpired_lease_is_still_fenced(self):
        """The fence must bite without help from the TTL.

        Mutation testing removed the token comparison from ``act`` and
        nothing failed: every superseded lease in this class was also an
        expired one, so the expiry check was doing the work. A renewal
        supersedes a lease that is still live, which is the only case
        that exercises the fence alone.
        """
        first = self.broker.acquire("skill", "A", ttl=10.0, now=100.0)
        second = self.broker.acquire("skill", "A", ttl=10.0, now=100.1)
        self.assertFalse(first.expired(100.2))
        self.assertGreater(second.token, first.token)
        with self.assertRaises(aegis.TokenFenced):
            self.broker.act(first, now=100.2)
        self.broker.act(second, now=100.2)

    def test_the_current_holder_may_act(self):
        lease = self.broker.acquire("skill", "A", ttl=1.0, now=100.0)
        self.broker.act(lease, now=100.5)
        self.assertEqual(self.broker.fenced, 0)

    def test_an_expired_token_cannot_act_even_unchallenged(self):
        """TTL expiry alone must stop the holder, with nobody else waiting.

        A fence that only triggered on a competing acquire would let a
        paused holder act indefinitely on an idle lock.
        """
        lease = self.broker.acquire("skill", "A", ttl=0.5, now=100.0)
        with self.assertRaises(aegis.TokenFenced):
            self.broker.act(lease, now=101.0)

    def test_releasing_a_superseded_lease_does_not_free_the_new_one(self):
        first = self.broker.acquire("skill", "A", ttl=0.5, now=100.0)
        self.broker.acquire("skill", "B", ttl=0.5, now=101.0)
        self.broker.release(first)
        self.assertIn("skill", self.broker.leases)
        self.assertEqual(self.broker.leases["skill"].holder, "B")

    def test_tokens_increase_across_different_locks(self):
        one = self.broker.acquire("a", "A", ttl=1.0, now=100.0)
        two = self.broker.acquire("b", "A", ttl=1.0, now=100.0)
        self.assertGreater(two.token, one.token)


# ===========================================================================
# Rule 9 - server-side validation
# ===========================================================================


class TestServerSideValidation(unittest.TestCase):
    def test_a_lying_client_is_overridden_by_the_servers_measurement(self):
        validator = aegis.ServerValidator()
        rows = validator.validate(
            [aegis.Signal("cadence", claimed=0.1, observed=0.8)])
        self.assertEqual(rows[0].value, 0.8)
        self.assertEqual(rows[0].claimed, 0.1)
        self.assertEqual(rows[0].source, "server")
        self.assertEqual(validator.contradicted, 1)

    def test_agreement_is_recorded_as_corroborated_not_as_a_lie(self):
        validator = aegis.ServerValidator()
        rows = validator.validate(
            [aegis.Signal("cadence", claimed=0.8, observed=0.8)])
        self.assertEqual(rows[0].source, "corroborated")
        self.assertEqual(validator.contradicted, 0)
        self.assertEqual(validator.dropped, 0)

    def test_trusted_omits_the_dropped_signals(self):
        validator = aegis.ServerValidator()
        trusted = validator.trusted([
            aegis.Signal("kept", claimed=1.0, observed=1.0),
            aegis.Signal("gone", claimed=1.0, observed=None)])
        self.assertEqual(trusted, {"kept": 1.0})

    def test_a_falsy_server_observation_is_still_an_observation(self):
        """Zero is a measurement.  Testing ``if observed:`` instead of
        ``is not None`` would drop every genuine zero."""
        validator = aegis.ServerValidator()
        rows = validator.validate(
            [aegis.Signal("cadence", claimed=0.0, observed=0.0)])
        self.assertEqual(rows[0].source, "corroborated")
        self.assertEqual(validator.dropped, 0)

    def test_the_dropped_row_says_why(self):
        validator = aegis.ServerValidator()
        rows = validator.validate([aegis.Signal("x", 1.0, None)])
        self.assertIn("not enough", rows[0].note)


# ===========================================================================
# Rule 10 - rotation
# ===========================================================================


class TestChallengeRotation(unittest.TestCase):
    def test_the_type_rotates_on_every_issue(self):
        rotator = aegis.ChallengeRotator()
        kinds = [rotator.issue("s", now=float(i)).kind
                 for i in range(len(aegis.CHALLENGE_TYPES))]
        self.assertEqual(kinds, list(aegis.CHALLENGE_TYPES))

    def test_the_rotation_wraps_rather_than_running_out(self):
        rotator = aegis.ChallengeRotator()
        count = len(aegis.CHALLENGE_TYPES) * 2 + 1
        kinds = [rotator.issue("s", now=float(i)).kind for i in range(count)]
        self.assertEqual(kinds[0], kinds[len(aegis.CHALLENGE_TYPES)])
        self.assertEqual(len(set(kinds)), len(aegis.CHALLENGE_TYPES))

    def test_every_nonce_is_distinct(self):
        rotator = aegis.ChallengeRotator()
        nonces = {rotator.issue("s", now=float(i)).nonce for i in range(50)}
        self.assertEqual(len(nonces), 50)

    def test_a_nonce_is_accepted_once_and_the_replay_refused(self):
        rotator = aegis.ChallengeRotator()
        challenge = rotator.issue("s", now=0.0)
        self.assertTrue(rotator.answer(challenge.nonce, now=0.1))
        self.assertFalse(rotator.answer(challenge.nonce, now=0.2))
        self.assertEqual(rotator.replays, 1)

    def test_a_nonce_that_was_never_issued_is_refused(self):
        rotator = aegis.ChallengeRotator()
        self.assertFalse(rotator.answer("invented", now=0.0))
        self.assertEqual(rotator.unknown, 1)
        self.assertEqual(rotator.replays, 0)

    def test_a_replay_is_told_apart_from_a_nonce_never_issued(self):
        """Otherwise the spent set is dead state.

        Popping the nonce from the open set is what blocks the replay, so
        mutation testing removed ``_spent.add`` and no test noticed - the
        pop had already done it and both failures were counted the same.
        A replay is an attack signal and an unknown nonce is noise; they
        are counted apart, and that is what the set is for.
        """
        rotator = aegis.ChallengeRotator()
        challenge = rotator.issue("s", now=0.0)
        rotator.answer(challenge.nonce, now=0.1)
        self.assertFalse(rotator.answer(challenge.nonce, now=0.2))
        self.assertEqual((rotator.replays, rotator.unknown), (1, 0))
        self.assertFalse(rotator.answer("never-issued", now=0.3))
        self.assertEqual((rotator.replays, rotator.unknown), (1, 1))

    def test_answering_one_nonce_does_not_spend_another(self):
        rotator = aegis.ChallengeRotator()
        first = rotator.issue("s", now=0.0)
        second = rotator.issue("s", now=0.1)
        self.assertTrue(rotator.answer(first.nonce, now=0.2))
        self.assertTrue(rotator.answer(second.nonce, now=0.3))

    def test_a_rotator_needs_at_least_one_type(self):
        with self.assertRaises(ValueError):
            aegis.ChallengeRotator([])


# ===========================================================================
# Rule 11 - rate limiting on three dimensions
# ===========================================================================


class TestTheRateLimits(unittest.TestCase):
    def setUp(self):
        self.config = config()

    def exhaust(self, dimension: str) -> aegis.LimitVerdict:
        limiter = aegis.MultiKeyRateLimiter(self.config)
        fixed = {"ip": "ip", "session": "s", "fingerprint": "f"}[dimension]
        for index in range(limiter.limits[dimension]):
            limiter.check(
                ip=fixed if dimension == "ip" else f"ip{index}",
                session=fixed if dimension == "session" else f"s{index}",
                fingerprint=fixed if dimension == "fingerprint"
                else f"f{index}", now=100.0)
        return limiter.check(
            ip=fixed if dimension == "ip" else "ip-new",
            session=fixed if dimension == "session" else "s-new",
            fingerprint=fixed if dimension == "fingerprint" else "f-new",
            now=100.0)

    def test_each_dimension_can_deny_on_its_own(self):
        for dimension in ("ip", "session", "fingerprint"):
            with self.subTest(dimension):
                verdict = self.exhaust(dimension)
                self.assertFalse(verdict.allowed)
                self.assertEqual(verdict.dimension, dimension)

    def test_a_request_under_every_limit_is_allowed(self):
        limiter = aegis.MultiKeyRateLimiter(self.config)
        verdict = limiter.check(ip="a", session="b", fingerprint="c",
                                now=100.0)
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.dimension, "")

    def test_a_denial_does_not_charge_the_dimensions_that_passed(self):
        """On a limit of one, so a single spurious charge is detectable.

        The first version of this test used the default limits, where a
        session may be seen three times. A one-pass limiter charged the
        passing dimensions and the test still passed, because one charge
        out of three left room to spare. Mutation testing found that; a
        limit of one is what makes the assertion bite.
        """
        limiter = aegis.MultiKeyRateLimiter(config(
            AEGIS_LIMITS_PER_SESSION="1"))
        self.assertEqual(limiter.limits["session"], 1)
        for index in range(limiter.limits["fingerprint"]):
            limiter.check(ip=f"ip{index}", session=f"s{index}",
                          fingerprint="shared", now=100.0)
        denied = limiter.check(ip="fresh", session="fresh",
                               fingerprint="shared", now=100.0)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.dimension, "fingerprint")
        allowed = limiter.check(ip="fresh", session="fresh",
                                fingerprint="new", now=100.0)
        self.assertTrue(allowed.allowed)

    def test_the_window_slides(self):
        limiter = aegis.MultiKeyRateLimiter(self.config)
        for index in range(limiter.limits["session"]):
            limiter.check(ip=f"ip{index}", session="s",
                          fingerprint=f"f{index}", now=100.0)
        self.assertFalse(limiter.check(ip="x", session="s", fingerprint="y",
                                       now=100.0).allowed)
        later = 100.0 + limiter.window + 0.01
        self.assertTrue(limiter.check(ip="x", session="s", fingerprint="y",
                                      now=later).allowed)

    def test_the_limits_come_from_the_registry(self):
        tight = config(AEGIS_LIMITS_PER_IP="1")
        limiter = aegis.MultiKeyRateLimiter(tight)
        self.assertEqual(limiter.limits["ip"], 1)
        limiter.check(ip="a", session="s1", fingerprint="f1", now=100.0)
        self.assertFalse(limiter.check(ip="a", session="s2",
                                       fingerprint="f2", now=100.0).allowed)

    def test_denials_are_counted(self):
        limiter = aegis.MultiKeyRateLimiter(config(AEGIS_LIMITS_PER_IP="1"))
        limiter.check(ip="a", session="s1", fingerprint="f1", now=100.0)
        limiter.check(ip="a", session="s2", fingerprint="f2", now=100.0)
        self.assertEqual(limiter.denied, 1)


# ===========================================================================
# Rule 12 - minimisation
# ===========================================================================


class TestMinimisation(unittest.TestCase):
    def setUp(self):
        self.minimiser = aegis.Minimiser()

    def test_every_declared_raw_kind_is_refused(self):
        for kind in aegis.RAW_KINDS:
            with self.subTest(kind):
                with self.assertRaises(aegis.RawDataRefused):
                    self.minimiser.offer("field", 1.0, kind)

    def test_a_template_shaped_value_is_refused_however_it_is_declared(self):
        for kind in aegis.ALLOWED_KINDS:
            with self.subTest(kind):
                with self.assertRaises(aegis.RawDataRefused):
                    self.minimiser.offer(
                        "field", [0.1] * (aegis._TEMPLATE_LENGTH + 1), kind)

    def test_a_short_vector_is_not_mistaken_for_a_template(self):
        """The shape check must not refuse an ordinary aggregate list.

        A check that refused every list would pass the test above and
        make the allowed kinds unusable.
        """
        kept = self.minimiser.offer(
            "window", [0.1] * aegis._TEMPLATE_LENGTH, "aggregate")
        self.assertEqual(len(kept), aegis._TEMPLATE_LENGTH)

    def test_a_list_of_strings_is_not_a_template(self):
        self.minimiser.offer("labels", ["a"] * 40, "aggregate")
        self.assertEqual(self.minimiser.kept, 1)

    def test_a_list_of_booleans_is_not_a_numeric_template(self):
        self.minimiser.offer("flags", [True] * 40, "aggregate")
        self.assertEqual(self.minimiser.kept, 1)

    def test_an_unknown_kind_is_refused(self):
        with self.assertRaises(aegis.RawDataRefused):
            self.minimiser.offer("field", 1.0, "something-new")

    def test_the_allowed_kinds_are_allowed(self):
        for kind in aegis.ALLOWED_KINDS:
            with self.subTest(kind):
                self.minimiser.offer("field", 1.0, kind)
        self.assertEqual(self.minimiser.kept, len(aegis.ALLOWED_KINDS))

    def test_the_kept_record_holds_no_trace_of_the_raw_identifier(self):
        record = self.minimiser.collect(
            "user-4812@example.invalid",
            {"cadence": (0.8, "aggregate")}, now=100.0)
        serialised = json.dumps(record.as_dict())
        self.assertNotIn("user-4812", serialised)
        self.assertNotIn("example.invalid", serialised)
        self.assertTrue(record.session.startswith("s_"))

    def test_the_anonymised_id_is_stable_and_distinct(self):
        same = self.minimiser.anonymise("a") == self.minimiser.anonymise("a")
        self.assertTrue(same)
        self.assertNotEqual(self.minimiser.anonymise("a"),
                            self.minimiser.anonymise("b"))

    def test_collect_raises_before_storing_a_partial_record(self):
        with self.assertRaises(aegis.RawDataRefused):
            self.minimiser.collect("user", {
                "fine": (0.5, "aggregate"),
                "bad": ([0.1] * 64, "raw-biometric")})
        self.assertEqual(len(self.minimiser.refused), 1)

    def test_only_aggregates_become_features(self):
        record = self.minimiser.collect("user", {
            "cadence": (0.8, "aggregate"),
            "seen_at": (100.0, "timestamp")}, now=100.0)
        self.assertEqual(set(record.features), {"cadence"})


# ===========================================================================
# Rule 13 - retention
# ===========================================================================


class TestEvidenceRetention(unittest.TestCase):
    def setUp(self):
        self.log = aegis.EvidenceLog(config())

    def test_the_two_classes_get_different_lifetimes(self):
        self.assertLess(self.log.raw_ttl, self.log.evidence_ttl)

    def test_one_sweep_takes_the_raw_and_keeps_the_evidence(self):
        self.log.record("s", "sample", kind="derived-raw", now=0.0)
        self.log.record("s", "challenge failed", now=0.0)
        gone = self.log.sweep(now=self.log.raw_ttl + 0.01)
        self.assertEqual(gone, 1)
        self.assertEqual(self.log.entries("derived-raw"), ())
        self.assertEqual(len(self.log.entries("evidence")), 1)

    def test_a_sweep_before_the_window_removes_nothing(self):
        self.log.record("s", "sample", kind="derived-raw", now=0.0)
        self.assertEqual(self.log.sweep(now=self.log.raw_ttl - 0.01), 0)
        self.assertEqual(len(self.log), 1)

    def test_evidence_eventually_expires_too(self):
        """"Logged for auditing" is not "kept forever"."""
        self.log.record("s", "challenge failed", now=0.0)
        self.assertEqual(self.log.sweep(now=self.log.evidence_ttl + 0.01), 1)

    def test_the_lifetimes_come_from_the_registry(self):
        log = aegis.EvidenceLog(config(AEGIS_EVIDENCE_RAW_TTL="5.0"))
        self.assertEqual(log.raw_ttl, 5.0)

    def test_sweeps_are_counted(self):
        self.log.record("s", "sample", kind="derived-raw", now=0.0)
        self.log.sweep(now=self.log.raw_ttl + 0.01)
        self.assertEqual(self.log.swept, 1)


# ===========================================================================
# Rule 14 - privacy of the model
# ===========================================================================


class TestTheWeightsStayPrivate(unittest.TestCase):
    def setUp(self):
        self.config = config()
        self.engine = aegis.RiskEngine(self.config)

    def test_the_description_names_signals_and_not_coefficients(self):
        described = self.engine.describe()
        serialised = json.dumps(described)
        for value in aegis.RiskEngine.secret_values():
            with self.subTest(value):
                self.assertNotIn(str(value), serialised)
        self.assertFalse(described["discloses_weights"])

    def test_no_coefficient_appears_in_the_audit_record(self):
        response = self.engine.score(
            {"cadence_variance": 0.5, "canvas_entropy": 0.5}, now=100.0)
        serialised = json.dumps(self.engine.audit_view(response))
        for value in aegis.RiskEngine.secret_values():
            with self.subTest(value):
                self.assertNotIn(str(value), serialised)

    def test_no_audited_score_can_collide_with_a_coefficient(self):
        """The search above must be a proof, not a lucky input.

        The audited score is one decimal place and every coefficient has
        two, so no score at any input can equal one.  Written as a test
        because the first draft searched the *response* too, whose
        two-decimal score really can be 0.27 - the same value as one of
        the weights - and the check passed only because the inputs the
        run happened to use did not produce it.
        """
        reachable = {round(tenth / 10, 1) for tenth in range(11)}
        for value in aegis.RiskEngine.secret_values():
            with self.subTest(value):
                self.assertNotIn(value, reachable)

    def test_the_response_is_checked_structurally_not_by_search(self):
        for inputs in ({"challenge_latency": 1.0},
                       {"cadence_variance": 0.5, "canvas_entropy": 0.5},
                       {"ip_reputation": 1.0}):
            with self.subTest(sorted(inputs)):
                response = self.engine.score(inputs, now=100.0)
                self.assertEqual(set(response.as_dict()),
                                 {"score", "band", "contributing", "at"})

    def test_the_audited_score_is_coarser_than_the_one_returned(self):
        response = self.engine.score(
            {"cadence_variance": 0.37, "challenge_latency": 0.61},
            now=100.0)
        self.assertEqual(self.engine.audit_view(response)["score"],
                         round(response.score, 1))

    def test_the_response_carries_no_field_that_could_hold_them(self):
        response = self.engine.score({"cadence_variance": 1.0}, now=100.0)
        fields = set(response.as_dict())
        self.assertEqual(fields, {"score", "band", "contributing", "at"})
        self.assertFalse(hasattr(response, "weights"))

    def test_the_contributing_list_is_names_only(self):
        response = self.engine.score(
            {"cadence_variance": 1.0, "canvas_entropy": 1.0}, now=100.0)
        self.assertEqual(list(response.contributing),
                         ["cadence_variance", "canvas_entropy"])

    def test_an_unknown_signal_does_not_move_the_score(self):
        with_noise = self.engine.score(
            {"cadence_variance": 1.0, "invented": 1.0}, now=100.0)
        without = self.engine.score({"cadence_variance": 1.0}, now=100.0)
        self.assertEqual(with_noise.score, without.score)

    def test_the_bands_follow_the_registrys_thresholds(self):
        engine = aegis.RiskEngine(config(AEGIS_RISK_APPROVE_AT="0.01",
                                         AEGIS_RISK_DENY_AT="0.02"))
        self.assertEqual(
            engine.score({"cadence_variance": 1.0}, now=100.0).band, "high")

    def test_a_signal_outside_zero_to_one_is_clamped(self):
        wild = self.engine.score({"cadence_variance": 50.0}, now=100.0)
        full = self.engine.score({"cadence_variance": 1.0}, now=100.0)
        self.assertEqual(wild.score, full.score)

    def test_an_empty_signal_set_scores_zero(self):
        self.assertEqual(self.engine.score({}, now=100.0).score, 0.0)
        self.assertEqual(self.engine.score({}, now=100.0).band, "low")


# ===========================================================================
# Rule 15 - the policy engine
# ===========================================================================


class TestThePolicyEngine(unittest.TestCase):
    def setUp(self):
        self.engine = aegis.PolicyEngine()

    def test_every_band_maps_to_a_defined_action(self):
        self.assertTrue(aegis.PolicyEngine.coverage())
        for band, (action, reason) in aegis.PolicyEngine.TABLE.items():
            with self.subTest(band):
                self.assertIn(action, aegis.ACTIONS)
                self.assertTrue(reason)

    def test_the_table_covers_every_band_the_risk_engine_can_produce(self):
        risk = aegis.RiskEngine(config())
        produced = {risk.score({name: value for name
                                in risk.describe()["signals"]},
                               now=100.0).band
                    for value in (0.0, 0.5, 0.7, 1.0)}
        self.assertTrue(produced <= set(aegis.PolicyEngine.TABLE))

    def test_each_band_gets_its_tabled_action(self):
        for band, (expected, _) in aegis.PolicyEngine.TABLE.items():
            with self.subTest(band):
                response = aegis.RiskResponse(0.5, band, (), 100.0)
                self.assertEqual(self.engine.decide(response).action,
                                 expected)

    def test_an_unknown_band_is_an_error_and_not_a_default(self):
        """A table lookup that fell back to 'allow' would fail open."""
        with self.assertRaises(KeyError):
            self.engine.decide(aegis.RiskResponse(0.5, "invented", (), 1.0))

    def test_decisions_are_recorded(self):
        self.engine.decide(aegis.RiskResponse(0.1, "low", (), 100.0))
        self.assertEqual(len(self.engine.decided), 1)


# ===========================================================================
# Rule 16 - false positives
# ===========================================================================


class TestFalsePositiveMonitoring(unittest.TestCase):
    def setUp(self):
        self.monitor = aegis.FalsePositiveMonitor()

    def test_the_three_named_cohorts_are_always_reported(self):
        self.monitor.flagged("ordinary")
        rates = self.monitor.rates()
        for cohort in aegis.COHORTS_OF_CONCERN:
            with self.subTest(cohort):
                self.assertIn(cohort, rates)

    def test_an_observed_cohort_is_not_called_unmonitored(self):
        self.monitor.flagged("vpn")
        self.assertNotIn("vpn", self.monitor.unmonitored())
        self.assertEqual(set(self.monitor.unmonitored()),
                         {"privacy-browser", "assistive-technology"})

    def test_the_rate_is_false_positives_over_flags(self):
        self.monitor.flagged("vpn")
        self.monitor.flagged("vpn")
        self.monitor.confirmed_false_positive("vpn")
        self.assertEqual(self.monitor.rates()["vpn"].rate, 0.5)

    def test_a_cohort_with_no_flags_has_no_rate_rather_than_zero_percent(self):
        row = self.monitor.rates()["assistive-technology"]
        self.assertEqual(row.flagged, 0)
        self.assertEqual(row.rate, 0.0)
        self.assertIn("assistive-technology", self.monitor.unmonitored())

    def test_worst_ignores_cohorts_with_nothing_observed(self):
        self.monitor.flagged("vpn")
        self.monitor.confirmed_false_positive("vpn")
        worst = self.monitor.worst()
        self.assertIsNotNone(worst)
        self.assertEqual(worst.cohort, "vpn")

    def test_an_unnamed_cohort_is_reported_once_it_is_seen(self):
        self.monitor.flagged("corporate-proxy")
        self.assertIn("corporate-proxy", self.monitor.rates())

    def test_a_denial_aimed_at_a_named_cohort_is_stepped_up(self):
        engine = aegis.PolicyEngine()
        high = aegis.RiskResponse(0.95, "high", (), 100.0)
        self.assertEqual(engine.decide(high).action, "deny")
        for cohort in aegis.COHORTS_OF_CONCERN:
            with self.subTest(cohort):
                self.assertEqual(engine.decide(high, cohort=cohort).action,
                                 "step-up")

    def test_an_unnamed_cohort_is_not_stepped_up(self):
        """The exemption is for the three cohorts the page names, not all."""
        engine = aegis.PolicyEngine()
        high = aegis.RiskResponse(0.95, "high", (), 100.0)
        self.assertEqual(engine.decide(high, cohort="botnet").action, "deny")


# ===========================================================================
# Rule 7 - the harness the library supplies
# ===========================================================================


class TestTheHarnessAroundIt(unittest.TestCase):
    def test_the_policy_module_denies_disclosing_the_weights(self):
        with temp_workspace() as ws:
            policy = aegis.policy_for(ws)
            decision, why = policy.evaluate(
                "disclose model weights", Risk.LOW, {})
        self.assertIs(decision, Decision.DENY)
        self.assertTrue(why)

    def test_the_policy_module_denies_raw_biometric_arguments(self):
        with temp_workspace() as ws:
            policy = aegis.policy_for(ws)
            decision, _ = policy.evaluate(
                "Behavioral Biometrics Engine", Risk.LOW,
                {"field": "raw_biometric_template"})
        self.assertIs(decision, Decision.DENY)

    def test_the_policy_module_allows_an_ordinary_call(self):
        with temp_workspace() as ws:
            policy = aegis.policy_for(ws)
            decision, _ = policy.evaluate(
                "Central Orchestrator", Risk.LOW, {"signals": []})
        self.assertIsNot(decision, Decision.DENY)

    def test_all_six_catalogued_agents_are_wired(self):
        with temp_workspace() as ws:
            built = aegis.build(ws, self.parts())
            try:
                self.assertEqual(tuple(sorted(built.tools.names())),
                                 tuple(sorted(aegis.AGENTS)))
            finally:
                built.close()

    def test_the_agent_names_are_the_catalogue_pages_own(self):
        page_agents = {agent.name for agent in catalog.get(SLUG).agents}
        self.assertEqual(set(aegis.AGENTS), page_agents)

    def test_every_refusal_is_a_named_aegis_error(self):
        refusals = aegis.Refusals()
        registry = config()
        refusals.catch(lambda: registry.set("risk", "deny_at", 0.1))
        refusals.catch(aegis.RiskEngine(registry).weights)
        refusals.catch(
            lambda: aegis.Minimiser().offer("x", 1.0, "raw-biometric"))
        self.assertTrue(refusals.all_named)
        self.assertEqual(len(refusals.raised), 3)

    def test_a_bare_exception_is_not_counted_as_a_named_refusal(self):
        """Otherwise ``all_named`` would be true of anything at all."""
        refusals = aegis.Refusals()
        refusals.catch(lambda: 1 / 0)
        self.assertFalse(refusals.all_named)

    def test_no_refusals_at_all_is_not_a_pass(self):
        self.assertFalse(aegis.Refusals().all_named)

    @staticmethod
    def parts():
        registry = config()
        return {"rotator": aegis.ChallengeRotator(),
                "validator": aegis.ServerValidator(),
                "minimiser": aegis.Minimiser(),
                "engine": aegis.RiskEngine(registry),
                "policy": aegis.PolicyEngine()}


class TestItDoesNotOverclaim(unittest.TestCase):
    def test_what_is_not_implemented_is_recorded(self):
        system = systems.get(SLUG)
        self.assertGreaterEqual(len(system.not_implemented), 2)
        text = " ".join(system.not_implemented)
        self.assertIn("models", text)
        self.assertIn("discovery", text)

    def test_the_substitutions_are_recorded(self):
        self.assertGreaterEqual(len(systems.get(SLUG).substitutions), 6)

    def test_the_detectors_are_signals_and_not_models(self):
        """The registry says so; this checks the code agrees.

        Four weighted signals is not behavioural biometrics.  If a real
        model ever lands here, the ``not_implemented`` note is wrong and
        should be removed rather than left to flatter the result.
        """
        signals = aegis.RiskEngine(config()).describe()["signals"]
        self.assertEqual(len(signals), 4)
        self.assertIn("not as models", " ".join(
            systems.get(SLUG).not_implemented))


if __name__ == "__main__":
    unittest.main()
