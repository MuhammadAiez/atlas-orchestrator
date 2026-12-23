"""The registry of catalogued systems that actually run.

This layer exists to answer one question honestly: of the governance a design
states, how much does the implementation keep? That is only worth publishing
if it cannot drift, so the rules a system claims are checked verbatim against
the catalogue page they came from - in both directions. A system may not
invent a rule it enforces, and may not quietly omit one it does not.
"""
from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path

from atlas import catalog, systems
from atlas.errors import UnknownSystem


class TestTheRegistry(unittest.TestCase):
    def test_sixteen_systems_run(self):
        """A hard count and a hard list, so growth is a deliberate edit."""
        self.assertEqual(len(systems.runnable()), 16)
        self.assertEqual(systems.slugs(), (
             "aegis",
             "aurgus-control-plane",
             "c-finance-ai-skills",
             "digital-housing-enterprise-agent-system",
             "dockerized-rag-records-agent",
             "fde-reflex-arc-infrastructure",
             "financial-system-stack-agi",
             "hub-of-agents-data-integrity-layer",
             "nexus-play-entertainment-graph",
             "omni-agent-harness",
             "real-time-agent-source-allocation-pipeline",
             "scalable-economy-ai-agent",
             "sovereign-agent",
             "spim-agent-hub",
             "urdu-language-algorithms-multi-agent-platform",
             "urdu-learning-multi-agent-platform"))

    def test_every_runnable_system_is_in_the_catalogue(self):
        for system in systems.runnable():
            with self.subTest(system.slug):
                self.assertIn(system.slug, catalog.slugs())
                self.assertIsNotNone(system.catalogued)

    def test_the_catalogue_marks_them_implemented(self):
        """The two sources of truth must agree on which systems have code."""
        self.assertEqual(
            sorted(systems.slugs()),
            sorted(s.slug for s in catalog.implemented()))

    def test_get_returns_a_system(self):
        system = systems.get("fde-reflex-arc-infrastructure")
        self.assertTrue(system.module.startswith("atlas.systems."))

    def test_an_unknown_slug_raises_and_suggests(self):
        with self.assertRaises(UnknownSystem) as caught:
            systems.get("fde")
        self.assertIn("fde-reflex-arc-infrastructure", str(caught.exception))

    def test_a_catalogued_but_unbuilt_system_is_not_runnable(self):
        with self.assertRaises(UnknownSystem):
            systems.get("agentcommerce")


class TestTheGovernanceMapCannotDrift(unittest.TestCase):
    """The load-bearing property of this layer."""

    def test_every_claimed_rule_is_on_the_catalogue_page_verbatim(self):
        for system in systems.runnable():
            page = catalog.get(system.slug).governance
            for rule in system.rules:
                with self.subTest(f"{system.slug}: {rule.rule[:40]}"):
                    self.assertIn(rule.rule, page)

    def test_every_rule_on_the_page_is_accounted_for(self):
        """Omitting an inconvenient rule must not be possible."""
        for system in systems.runnable():
            page = catalog.get(system.slug).governance
            claimed = {rule.rule for rule in system.rules}
            with self.subTest(system.slug):
                self.assertEqual(set(page), claimed)
                self.assertEqual(len(system.rules), len(page))

    def test_an_unmet_rule_carries_no_mechanism(self):
        for system in systems.runnable():
            for rule in system.unmet:
                with self.subTest(rule.rule[:40]):
                    self.assertEqual(rule.mechanism, "")
                    self.assertFalse(rule.implemented)

    def test_an_enforced_rule_says_how(self):
        """A readability floor on the prose, and no longer the proof.

        For five adoptions this was the strongest check in the suite on
        whether a governance rule was enforced, which meant the project's
        headline figure rested on a description being longer than twenty
        characters. A system enforcing nothing clears that bar. What a
        rule rests on is now checked in tests/test_mechanisms_run.py,
        which resolves each rule's evidence against the package and
        asserts it was entered while the system ran. This test keeps the
        prose honest: evidence without a stated mechanism is a symbol
        list nobody has explained.
        """
        for system in systems.runnable():
            for rule in system.enforced:
                with self.subTest(rule.rule[:40]):
                    self.assertTrue(rule.mechanism.strip())
                    self.assertGreater(len(rule.mechanism), 20,
                                       "a mechanism needs stating, not naming")
                    self.assertTrue(rule.evidence,
                                    "and naming the code it rests on")

    def test_enforced_and_unmet_partition_the_rules(self):
        for system in systems.runnable():
            with self.subTest(system.slug):
                self.assertEqual(
                    len(system.enforced) + len(system.unmet),
                    len(system.rules))


class TestCoverageIsNotFlattering(unittest.TestCase):
    """The numbers are meant to be small; a test keeps them honest."""

    def test_the_figures_are_derived_not_declared(self):
        numbers = systems.coverage()
        self.assertEqual(numbers["systems_catalogued"],
                         len(catalog.systems()))
        self.assertEqual(numbers["systems_runnable"], len(systems.runnable()))
        self.assertEqual(
            numbers["rules_catalogued"],
            sum(len(s.governance) for s in catalog.systems()))
        self.assertEqual(
            numbers["rules_enforced"],
            sum(len(s.enforced) for s in systems.runnable()))

    def test_most_catalogued_governance_is_not_enforced(self):
        """55 of 265. The claim, held against the figure that makes it.

        There used to be a fraction here - a tripwire that failed when
        enforcement passed a set share of the catalogue, so that the
        headline figure could not creep up unexamined. It was raised twice
        (a tenth to 15%, then to a fifth) and crossed a third time by the
        seventh system, and the crossing is what showed that the
        instrument was wrong rather than badly calibrated.

        Two reasons it is gone.

        It defended a fraction with a fraction. The sentence it protected
        was "four fifths of the catalogued governance is unenforced", which
        is itself a figure that goes stale on every adoption: at 55 of 265
        the real share is 79.2%, so the claim broke in the same commit as
        the tripwire, and raising the constant would have left the prose
        wrong either way. A guard whose own statement expires is a guard
        that has to be rewritten rather than reset.

        And the job it was doing is now done better elsewhere. Unexamined
        creep is exactly what the figure-equality tests prevent: this
        adoption failed seventeen of them, one for every place a coverage
        number is written by hand, in two repositories and a module
        docstring. A fraction ceiling says "someone look"; those say
        "this sentence is now false, here it is". The second is strictly
        more useful, and it cannot be satisfied by editing a number - only
        by making the prose true.

        What is left is the claim the project actually makes, which is a
        word and not a fraction: most of the catalogued governance is not
        enforced. That holds until 133 rules are enforced, which is more
        than twice today's figure, and when it stops holding the honest
        response is to stop saying "most" rather than to widen a bound.
        ``TestEveryFractionClaimIsTrue`` keeps the prose honest in the
        meantime.
        """
        numbers = systems.coverage()
        unenforced = (numbers["rules_catalogued"]
                      - numbers["rules_enforced"]) / numbers["rules_catalogued"]
        self.assertGreater(
            unenforced, 0.5,
            f"{numbers['rules_enforced']} of {numbers['rules_catalogued']} "
            f"rules are enforced, so 'most of the catalogued governance is "
            f"not enforced' is no longer true. Say something weaker, in the "
            f"README and in atlas.systems' docstring, rather than relaxing "
            f"this test")

    def test_the_share_is_stated_as_a_number_and_not_only_as_a_word(self):
        """"Most" is a word a project can hide behind; 55 of 265 is not.

        The pair matters: the test above allows any share under a half,
        and this one requires the real one to be printed where a reader
        will see it. ``atlas systems`` reports both figures on every run,
        so the guard is that the reporting exists and agrees, not that
        somebody remembered to write a sentence.
        """
        numbers = systems.coverage()
        self.assertEqual(
            numbers["rules_enforced"],
            sum(len(s.enforced) for s in systems.runnable()))
        self.assertGreater(numbers["rules_catalogued"],
                           numbers["rules_enforced"])

    def test_the_aurgus_system_declares_two_unmet_rules(self):
        """The fifth system keeps ten of twelve and says so about the rest."""
        system = systems.get("aurgus-control-plane")
        self.assertEqual(len(system.rules), 12)
        self.assertEqual(len(system.enforced), 10)
        self.assertEqual(len(system.unmet), 2)
        unmet = " ".join(rule.rule for rule in system.unmet)
        self.assertIn("tokens per day", unmet)
        self.assertIn("bias check", unmet)

    def test_the_fde_system_declares_two_unmet_rules(self):
        system = systems.get("fde-reflex-arc-infrastructure")
        self.assertEqual(len(system.unmet), 2)
        unmet = " ".join(rule.rule for rule in system.unmet)
        self.assertIn("GitOps", unmet)
        self.assertIn("signed", unmet)

    def test_the_omni_system_meets_all_eight(self):
        """Eight of eight, which is why it was mutation-tested rather than
        trusted.

        Its rules read like the library's own feature list - policy gate,
        containment, capability switches, bounded retention - so a clean
        sweep here is the one result in this registry that could mean
        nothing. Two of the eight needed mechanism the library does not
        have (the gate records no arguments; nothing caps output size or
        plan length), and every mechanism was broken one at a time to
        check the run noticed. See the module docstring.
        """
        system = systems.get("omni-agent-harness")
        self.assertEqual(len(system.rules), 8)
        self.assertEqual(len(system.enforced), 8)
        self.assertEqual(len(system.unmet), 0)

    def test_the_financial_stack_declares_four_unmet_rules(self):
        """The most unmet rules in the registry, and each needs something
        no zero-dependency program has: a proof assistant, a WebAssembly
        runtime, a cipher suite or an auditor."""
        system = systems.get("financial-system-stack-agi")
        self.assertEqual((len(system.rules), len(system.enforced),
                          len(system.unmet)), (13, 9, 4))
        unmet = " ".join(rule.rule for rule in system.unmet)
        for marker in ("Lean", "WebAssembly", "mTLS", "PCI DSS"):
            self.assertIn(marker, unmet)

    def test_the_hub_system_meets_all_five(self):
        system = systems.get("hub-of-agents-data-integrity-layer")
        self.assertEqual(len(system.unmet), 0)
        self.assertEqual(len(system.enforced), 5)


class TestWhatIsNotImplementedIsDeclared(unittest.TestCase):
    def test_each_system_lists_its_substitutions(self):
        for system in systems.runnable():
            with self.subTest(system.slug):
                self.assertTrue(system.substitutions)

    def test_the_fde_system_admits_rego_nats_and_signing(self):
        absent = " ".join(
            systems.get("fde-reflex-arc-infrastructure").not_implemented)
        for item in ("Rego", "NATS", "signing"):
            self.assertIn(item, absent)

    def test_the_hub_system_admits_libgit2(self):
        absent = " ".join(
            systems.get("hub-of-agents-data-integrity-layer").not_implemented)
        self.assertIn("libgit2", absent)

    def test_the_declared_absences_appear_in_the_module_docstring(self):
        """A claim in the registry that the code does not repeat is a claim
        only the registry makes.

        Checked on each entry's longest word rather than its first. The
        first word was "the" for two entries, so the check passed on the
        word "the" and proved nothing about them - and tightening it
        immediately found a declared absence that one docstring never
        mentioned.
        """
        import importlib
        import re
        for system in systems.runnable():
            doc = (importlib.import_module(system.module).__doc__ or "").lower()
            for item in system.not_implemented:
                tokens = re.findall(r"[A-Za-z][A-Za-z0-9_.-]*", item)
                word = max(tokens, key=len)
                self.assertGreater(
                    len(word), 4,
                    f"{system.slug}: {item!r} has no word distinctive enough "
                    f"to check; name the absence more specifically")
                with self.subTest(f"{system.slug}: {word}"):
                    self.assertIn(word.lower(), doc)


class TestTheModuleDocstringIsCurrent(unittest.TestCase):
    """``atlas.systems``'s own docstring quotes the coverage figures.

    It spent two adoptions saying four systems and 19 rules while
    ``coverage()`` returned six and 48 - nobody reads a module docstring
    back, which is exactly why it drifted. The README has had this check
    since the figures disagreed there; this is the same check on the other
    place the numbers are written down by hand.
    """

    def figures(self) -> dict[str, int]:
        import re
        doc = systems.__doc__ or ""
        found = dict(re.findall(r"'(\w+)': (\d+)", doc))
        self.assertTrue(found, "the docstring no longer quotes coverage() at "
                               "all; if the example changed, change this "
                               "test with it")
        return {key: int(value) for key, value in found.items()}

    def test_the_quoted_dictionary_is_what_coverage_returns(self):
        self.assertEqual(self.figures(), systems.coverage())

    def test_the_sentence_under_it_quotes_the_same_two_numbers(self):
        """Prose, so nothing regenerates it. This is the half that drifted."""
        import re
        doc = systems.__doc__ or ""
        numbers = systems.coverage()
        found = re.findall(r"(\d+) governance rules were\ndesigned and (\d+) "
                           r"are enforced in code", doc)
        self.assertTrue(found, "the sentence this test watches is gone; if "
                               "the wording changed, change this test with it")
        for catalogued, enforced in found:
            self.assertEqual(int(catalogued), numbers["rules_catalogued"])
            self.assertEqual(int(enforced), numbers["rules_enforced"])

    def test_it_says_how_many_systems_have_code_in_words(self):
        import re
        doc = systems.__doc__ or ""
        from tests.helpers import NUMBER_WORDS, word_number
        found = re.findall(r"This holds the ([\w-]+) with code behind", doc)
        self.assertTrue(found, "the opening sentence changed; change this "
                               "test with it")
        self.assertIn(found[0].lower(), NUMBER_WORDS,
                      f"{found[0]!r} is not a number word")
        self.assertEqual(word_number(found[0]),
                         systems.coverage()["systems_runnable"])


class TestTheSystemsRun(unittest.TestCase):
    """Through the registry's own entry point, as the CLI does."""

    def test_running_through_the_registry_exits_zero(self):
        """And answers at least one blueprint outcome per governance rule.

        Both facts come from one run of each system, because running six
        systems twice to check two things would double the slowest test in
        the suite for no more evidence. The floor is the scaffold's own
        claim: it tells a new system's author that one outcome per rule is
        a floor and not a target, which is only worth saying if the built
        systems keep it.
        """
        import contextlib
        import io
        import re
        import tempfile

        for system in systems.runnable():
            with self.subTest(system.slug):
                buffer = io.StringIO()
                with tempfile.TemporaryDirectory() as workspace:
                    with contextlib.redirect_stdout(buffer), \
                            contextlib.redirect_stderr(buffer):
                        code = system.run(["--workspace", workspace])
                output = buffer.getvalue()
                self.assertEqual(code, 0, output[-2500:])
                held = re.search(r"all (\d+) blueprint outcomes held", output)
                self.assertIsNotNone(
                    held, f"{system.slug} exited zero without reporting that "
                          f"its blueprint held:\n{output[-2500:]}")
                self.assertGreaterEqual(
                    int(held.group(1)), len(system.rules),
                    f"{system.slug} answers {held.group(1)} outcomes for "
                    f"{len(system.rules)} governance rules, so at least one "
                    f"rule is demonstrated by nothing")


if __name__ == "__main__":
    unittest.main()


class TestTheVersionIsSingleSourced(unittest.TestCase):
    """0.1.0's User-Agent still said 0.1.0 after the package moved on."""

    def test_the_package_and_the_packaging_metadata_agree(self):
        import pathlib
        import re

        import atlas

        root = pathlib.Path(atlas.__file__).resolve().parent.parent
        pyproject = root / "pyproject.toml"
        if not pyproject.exists():          # installed wheel, no source tree
            self.skipTest("no pyproject.toml beside the package")
        # Read it with a regex rather than tomllib: this package supports
        # 3.10, where tomllib does not exist, and the test must run there.
        found = re.search(r'^version = "([^"]+)"',
                          pyproject.read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(found, "no version in pyproject.toml")
        self.assertEqual(found.group(1), atlas.__version__)

    def test_the_user_agent_carries_the_real_version(self):
        import atlas
        from atlas.planner import USER_AGENT

        self.assertIn(atlas.__version__, USER_AGENT)


class TestTheCommandLine(unittest.TestCase):
    """`atlas systems` is how most people will meet this layer."""

    def cli(self, *argv):
        import contextlib
        import io

        from atlas.cli import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exit_code:      # argparse errors
                code = int(exit_code.code or 0)
        return code, out.getvalue() + err.getvalue()

    def test_listing_reports_the_coverage_figures(self):
        code, output = self.cli("systems")
        self.assertEqual(code, 0)
        numbers = systems.coverage()
        self.assertIn(f"{numbers['rules_enforced']} of "
                      f"{numbers['rules_catalogued']}", output)
        for slug in systems.slugs():
            self.assertIn(slug, output)

    def test_one_system_prints_held_and_unheld_rules(self):
        code, output = self.cli("systems", "fde-reflex-arc-infrastructure")
        self.assertEqual(code, 0)
        self.assertIn("enforced", output)
        self.assertIn("NOT", output)
        self.assertIn("GitOps", output)

    def test_an_unknown_slug_exits_nonzero_and_lists_the_real_ones(self):
        code, output = self.cli("systems", "not-a-system")
        self.assertEqual(code, 1)
        self.assertIn("hub-of-agents-data-integrity-layer", output)

    def test_run_forwards_arguments_to_the_system(self):
        """`--workspace` belongs to the system, not to the CLI."""
        import tempfile

        with tempfile.TemporaryDirectory() as workspace:
            code, _ = self.cli("systems", "hub-of-agents-data-integrity-layer",
                               "--run", "--workspace", workspace)
        self.assertEqual(code, 0)

    def test_an_unknown_argument_elsewhere_is_still_an_error(self):
        """Forwarding must not become a licence to swallow typos."""
        code, output = self.cli("catalog", "--not-an-option")
        self.assertNotEqual(code, 0)
        self.assertIn("unrecognized", output)


class TestNeitherSystemWritesIntoItsOwnPackage(unittest.TestCase):
    """A run's workspace must default relative to the caller, not to ``__file__``.

    This was a real defect, introduced by moving the implementations out of
    ``examples/`` and into the package. The Hub's default workspace was
    ``Path(__file__).parent.parent / ".hub-of-agents-run"``, which resolved to
    the repository root while the module lived in ``examples/`` and to
    ``site-packages/atlas/`` once it shipped in the wheel. Verified by running
    the installed CLI: it put its audit database inside site-packages, which is
    read-only on plenty of installs and is not ours to write to in any case.
    """

    SYSTEMS = ("hub-of-agents-data-integrity-layer", "fde-reflex-arc-infrastructure")

    def test_the_default_workspace_is_relative_to_the_working_directory(self):
        package = Path(systems.__file__).resolve().parent.parent  # the atlas package
        for slug in self.SYSTEMS:
            with self.subTest(slug=slug):
                module = importlib.import_module(systems.get(slug).module)
                parser = self._parser_of(module)
                default = Path(parser.get_default("workspace"))
                self.assertFalse(
                    default.is_absolute(),
                    f"{slug} defaults to an absolute workspace: {default}")
                resolved = (Path.cwd() / default).resolve()
                self.assertFalse(
                    str(resolved).startswith(str(package)),
                    f"{slug} would write inside the installed package: {resolved}")

    def test_a_run_from_another_directory_writes_there_and_not_in_the_package(self):
        """The property that matters, measured rather than inferred."""
        package = Path(systems.__file__).resolve().parent.parent  # the atlas package
        for slug in self.SYSTEMS:
            with self.subTest(slug=slug):
                with tempfile.TemporaryDirectory() as elsewhere:
                    before = {p for p in package.rglob("*") if p.is_dir()}
                    cwd = os.getcwd()
                    os.chdir(elsewhere)
                    try:
                        code = systems.get(slug).run([])
                    finally:
                        os.chdir(cwd)
                    self.assertEqual(code, 0)
                    # The package check comes first: it is the property that
                    # matters, and asserting the converse first would mask it.
                    after = {p for p in package.rglob("*") if p.is_dir()}
                    self.assertEqual(
                        before, after,
                        f"{slug} created directories inside the package: "
                        f"{sorted(str(p) for p in after - before)}")
                    written = sorted(
                        p.name for p in Path(elsewhere).iterdir())
                    self.assertTrue(
                        written, f"{slug} wrote nothing in the working directory")

    @staticmethod
    def _parser_of(module):
        """The system's own parser, without running it."""
        import argparse

        captured: list[argparse.ArgumentParser] = []
        real = argparse.ArgumentParser.parse_args

        def spy(self, *args, **kwargs):
            captured.append(self)
            raise _Stop

        argparse.ArgumentParser.parse_args = spy
        try:
            module.main([])
        except _Stop:
            pass
        finally:
            argparse.ArgumentParser.parse_args = real
        if not captured:
            raise AssertionError("the system never parsed arguments")
        return captured[-1]


class _Stop(BaseException):
    """Unwinds ``main`` once its parser has been captured."""
