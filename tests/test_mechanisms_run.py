"""Every rule reported as enforced names code, and that code runs.

The registry publishes one number the rest of this project is measured by:
of 265 governance rules designed, 71 are enforced in code. Until this module
existed, that number was computed from the length of a string. ``Mechanism``
held a rule and a prose description, ``implemented`` was ``bool(mechanism)``,
and the strongest check anywhere in the suite was::

    self.assertGreater(len(rule.mechanism), 20,
                       "a mechanism needs stating, not naming")

A fraudulent system was written to see what that would catch. Its tools
returned ``{"halted": True, "refused": True}`` as plain dictionary values and
enforced nothing whatsoever; its mechanisms named ``SignalBus.halt`` and
``ConfigReloader``, neither of which has ever existed in this package. Twenty
suite failures followed and every one was bookkeeping - ``'Eight' != 'Nine'``,
``71 != 75``, a word count in a README. Nothing failed because the mechanisms
were false. Nothing in the project linked a mechanism to code at all.

So each enforced rule now carries ``evidence``: the callables it rests on.
This module resolves every name against the package and then asserts it was
entered while that system ran. The two halves matter separately. Resolution
catches a mechanism citing code that does not exist. The trace catches one
citing code that exists and never runs - which is the more interesting
failure, because that is what a mechanism describing an intention rather
than a mechanism looks like.

Three kinds of name cannot serve as evidence, and ruling each one out was a
finding rather than a decision:

* **Data is not evidence.** ``AGENT_ROLES`` and ``Policy.deny_patterns``
  were both named by mechanisms, and neither is callable, so nothing is
  entered when the governance reads them. The honest citation is the
  function that reads them.
* **A class is not evidence.** ``KnowledgeStore`` has no code of its own;
  ``KnowledgeStore.remember`` does.
* **The blocked function is not evidence.** FDE's rule that
  ``fetch_artifact_at_runtime`` is on the policy deny list was first given
  that tool as its evidence. The tool resolves, and it never runs: the
  policy refuses it before its body is entered. Its *absence* from the
  trace is the rule being kept, so citing it would assert the refusal had
  failed. ``TestNothingWouldHavePassedThis`` keeps it as a fixture.

A system may also start this package's code as a process of its own, where no
profiler in this process can see. ``_ChildTrace`` puts ``child_trace.py`` in
front of such a process and reads back what it entered. A file must be byte
for byte the package's own, or it vouches for nothing.

Tool closures are indexed as well as module and class members. A governed
tool like ``push_record`` is defined inside ``make_push_record`` and is
exactly the code a rule about pushing rests on, so an index that saw only
top-level definitions would have forced six mechanisms to cite something
vaguer than the truth.
"""
from __future__ import annotations

import contextlib
import importlib
import inspect
import io
import os
import pathlib
import pkgutil
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest

import atlas
from atlas import systems

from . import helpers, together

#: Names entered by every system's run, so naming one says nothing about
#: which rule is kept. These are the harness: the blueprint ledger, the
#: entry point, the console helper. ``test_the_weak_set_is_still_exactly
#: _the_universal_set`` measures this against the runs rather than trusting
#: it, because a constant listing what does not count as proof is worth no
#: more than the README figures that drifted for two adoptions.
WEAK_EVIDENCE = frozenset({
    "AuditSink.close",
    "Blueprint.declare",
    "Blueprint.failed",
    "Blueprint.hold",
    "Blueprint.ok",
    "Blueprint.outcomes",
    "Blueprint.report",
    "Blueprint.unreached",
    "RunnableSystem.run",
    "blueprint",
    "main",
    "use_utf8_stdout",
})


def _index_code_objects() -> dict[types.CodeType, str]:
    """Map every code object in the package to the name a rule would cite.

    Module-level functions and assignments, classes, their methods and
    properties, and functions defined inside functions - the governed
    tools live in that last group.
    """
    modules = [module for module in list(sys.modules.values())
               if isinstance(module, types.ModuleType)
               and getattr(module, "__name__", "").startswith("atlas")]
    for info in pkgutil.walk_packages(atlas.__path__, "atlas."):
        try:
            modules.append(importlib.import_module(info.name))
        except Exception:                       # pragma: no cover - optional
            pass

    index: dict[types.CodeType, str] = {}
    seen: set[int] = set()

    def resolved(name: str) -> str | None:
        try:
            return str(pathlib.Path(name).resolve())
        except OSError:                         # pragma: no cover - synthetic
            return None

    #: The files of this package, by the same resolution the check below
    #: uses. Exact membership rather than a directory prefix: both sides go
    #: through ``Path.resolve`` in one process, so a Windows runner's short
    #: paths and drive-letter case cannot make the comparison fail quietly
    #: and leave the index empty - which would read as every citation being
    #: unresolvable rather than as a broken instrument.
    ours_files = {found for found in
                  (resolved(module.__file__) for module in modules
                   if getattr(module, "__file__", None))
                  if found is not None}

    def ours(code: types.CodeType) -> bool:
        """Code defined in this package.

        ``atlas`` imports ``functools.lru_cache``, which is a module-level
        callable like any other, and indexing it dragged in
        ``decorating_function`` and a generator expression from the
        standard library. Neither is governance and neither is ours.
        """
        if code.co_name.startswith("<"):        # comprehensions, lambdas
            return False
        return resolved(code.co_filename) in ours_files

    def nested(code: types.CodeType) -> None:
        for const in code.co_consts:
            if isinstance(const, types.CodeType) and ours(const):
                index.setdefault(const, const.co_name)
                nested(const)

    def walk(owner: object, prefix: str, depth: int) -> None:
        if depth > 2 or id(owner) in seen:
            return
        seen.add(id(owner))
        for attribute, value in list(vars(owner).items()):
            if attribute.startswith("__"):
                continue
            name = f"{prefix}.{attribute}" if prefix else attribute
            code = getattr(value, "__code__", None)
            if code is not None:
                if ours(code):
                    index.setdefault(code, name)
                    nested(code)
            elif isinstance(value, (staticmethod, classmethod)):
                code = getattr(value.__func__, "__code__", None)
                if code is not None and ours(code):
                    index.setdefault(code, name)
                    nested(code)
            elif isinstance(value, property):
                for accessor in (value.fget, value.fset, value.fdel):
                    code = getattr(accessor, "__code__", None)
                    if code is not None and ours(code):
                        index.setdefault(code, name)
            elif (inspect.isclass(value)
                  and getattr(value, "__module__", "").startswith("atlas")):
                walk(value, attribute, depth + 1)

    for module in modules:
        walk(module, "", 0)
    return index


class _ChildTrace:
    """Trace the package files a system starts as separate processes."""

    def __init__(self, index: dict[types.CodeType, str]) -> None:
        self.names = {(str(pathlib.Path(code.co_filename).resolve()),
                       code.co_firstlineno, code.co_name): name
                      for code, name in index.items()}
        self.files: dict[bytes, str] = {}
        for file in sorted({file for file, _, _ in self.names}):
            self.files[pathlib.Path(file).read_bytes()] = file
        self.started: list[str] = []

    def __enter__(self) -> "_ChildTrace":
        self.folder = tempfile.mkdtemp()
        self.real = subprocess.Popen
        outer = self

        class Popen(self.real):  # type: ignore[misc, name-defined]
            def __init__(self, args, *rest, **options):
                super().__init__(outer.wrap(args), *rest, **options)

        subprocess.Popen = Popen  # type: ignore[misc]
        return self

    def package_file(self, name: object) -> str | None:
        """The file of this package that ``name`` is, or is a copy of."""
        path = pathlib.Path(str(name))
        return self.files.get(path.read_bytes()) if path.is_file() else None

    def wrap(self, args: object) -> object:
        """The same command, through the tracer if it runs our own code."""
        if not isinstance(args, list) or args[:1] != [sys.executable]:
            return args
        for n, part in enumerate(args[1:], 1):
            ours = (str(args[n + 1:n + 2]).startswith("['atlas.")
                    if part == "-m" else self.package_file(part) is not None)
            if str(part).startswith("-") and part != "-m":
                continue
            if not ours:
                return args
            notes = os.path.join(self.folder, f"{len(self.started)}.txt")
            self.started.append(notes)
            tracer = pathlib.Path(__file__).with_name("child_trace.py")
            return [*args[:n], str(tracer), notes, *args[n:]]
        return args

    def entered(self) -> set[str]:
        """What the children entered, in files that are the package's own."""
        found = set()
        known_files: dict[str, str | None] = {}
        for notes in self.started:
            path = pathlib.Path(notes)
            for line in (path.read_text(encoding="utf-8").splitlines()
                         if path.exists() else []):
                number, name, written = line.split("\t")
                if written not in known_files:
                    known_files[written] = self.package_file(written)
                known = self.names.get((known_files[written], int(number),
                                        name))
                if known is not None:
                    found.add(known)
        return found

    def __exit__(self, *exception: object) -> bool:
        subprocess.Popen = self.real  # type: ignore[misc]
        self.seen = self.entered()
        shutil.rmtree(self.folder, ignore_errors=True)
        return False


class _Trace:
    """Record which indexed code objects are entered."""

    def __init__(self, index: dict[types.CodeType, str]) -> None:
        self.index = index
        self.entered: set[str] = set()
        self.children = _ChildTrace(index)

    def __enter__(self) -> "_Trace":
        self.children.__enter__()

        def profile(frame, event, argument):
            if event == "call":
                name = self.index.get(frame.f_code)
                if name is not None:
                    self.entered.add(name)

        # Four systems serve HTTP or write concurrently in threads, and
        # sys.setprofile sees only the calling thread.
        threading.setprofile(profile)
        sys.setprofile(profile)
        return self

    def __exit__(self, *exception: object) -> bool:
        sys.setprofile(None)
        threading.setprofile(None)
        self.children.__exit__(*exception)
        self.entered |= self.children.seen
        return False


#: Filled by setUpModule: every system is run once, because running eight
#: of them per test would be the slowest thing in the suite several times
#: over. Tracing costs about 20% on top of the runs themselves.
INDEX: dict[types.CodeType, str] = {}
NAMES: frozenset[str] = frozenset()
ENTERED: dict[str, frozenset[str]] = {}
#: What each system entered in processes of its own, as a part of the above.
IN_CHILDREN: dict[str, frozenset[str]] = {}


def setUpModule() -> None:
    global INDEX, NAMES
    INDEX = _index_code_objects()
    NAMES = frozenset(INDEX.values())
    for slug, (code, said, entered, below) in together.together(
            _traced, [s.slug for s in systems.runnable()]).items():
        if code != 0:                           # pragma: no cover - a red suite
            raise AssertionError(
                f"{slug} exited {code}; its evidence cannot be checked "
                f"against a run that failed:\n{said}")
        ENTERED[slug], IN_CHILDREN[slug] = entered, below


def _traced(slug: str) -> tuple[int, str, frozenset[str], frozenset[str]]:
    """One system in a process that runs a few of them: how it ended, what it
    said last, what it entered, and what of that in processes of its own."""
    global INDEX
    INDEX = INDEX or _index_code_objects()
    buffer = io.StringIO()
    system = systems.get(slug)                  # outside of what is traced
    with helpers.temp_workspace() as workspace:
        with contextlib.redirect_stdout(buffer), \
                contextlib.redirect_stderr(buffer), \
                _Trace(INDEX) as trace:
            code = system.run(["--workspace", str(workspace)])
    return code, buffer.getvalue()[-2000:], frozenset(trace.entered), \
        frozenset(trace.children.seen)


def unsupported(slug: str, evidence: tuple[str, ...]) -> tuple[str, ...]:
    """Why this evidence would not show the rule is enforced; () if it would.

    One function, used by the checks over the real registry and by the
    fixtures in ``TestNothingWouldHavePassedThis``. A detector only
    exercised on the cases it passes is the defect Stage 10 found in the
    blueprint outcomes, and it is not worth repeating here.
    """
    problems = []
    if not evidence:
        problems.append("names no code")
    for name in evidence:
        if name not in NAMES:
            problems.append(f"{name} is not callable code in this package")
        elif name not in ENTERED[slug]:
            problems.append(f"{name} exists but nothing entered it when "
                            f"{slug} ran")
    if evidence and not set(evidence) - WEAK_EVIDENCE:
        problems.append("names only harness every run enters, so it cannot "
                        "say which rule is kept")
    return tuple(problems)


class TestEveryEnforcedRuleRestsOnCode(unittest.TestCase):
    def test_an_enforced_rule_names_evidence_that_exists_and_runs(self):
        """The claim the whole project's headline figure depends on."""
        for system in systems.runnable():
            for rule in system.enforced:
                with self.subTest(system.slug, rule=rule.rule[:50]):
                    self.assertEqual(
                        unsupported(system.slug, rule.evidence), (),
                        f"{system.slug}: {rule.rule[:70]}")

    def test_a_rule_declared_unmet_claims_no_evidence(self):
        """The other direction: an unmet rule may not smuggle in a citation.

        Six rules across three systems are declared unmet. If one of them
        carried evidence, ``implemented`` would turn it back on and the
        coverage figure would rise without anybody writing a mechanism.
        """
        unmet = 0
        for system in systems.runnable():
            for rule in system.unmet:
                with self.subTest(system.slug, rule=rule.rule[:50]):
                    self.assertEqual(rule.evidence, ())
                    self.assertEqual(rule.mechanism, "")
                    unmet += 1
        self.assertEqual(unmet, systems.coverage()["rules_declared_unmet"])

    def test_the_coverage_figure_counts_only_rules_resting_on_code(self):
        """``rules_enforced`` is now a count of traced citations.

        Before this module it counted descriptions over twenty characters.
        The number did not change when the check did, which is the only
        reason it was worth publishing beforehand - but it was luck, not
        construction, and this test is what makes it construction.
        """
        counted = sum(len(system.enforced) for system in systems.runnable())
        self.assertEqual(counted, systems.coverage()["rules_enforced"])
        for system in systems.runnable():
            for rule in system.enforced:
                self.assertEqual(unsupported(system.slug, rule.evidence), ())

    def test_evidence_names_the_system_being_measured(self):
        """A symbol must run in *this* system's run, not merely somewhere.

        ``Policy.evaluate`` runs in seven of the eight. Were the trace
        pooled across systems, the eighth could cite it and pass.
        """
        pooled: set[str] = set()
        for entered in ENTERED.values():
            pooled |= entered
        for system in systems.runnable():
            for rule in system.enforced:
                for name in rule.evidence:
                    with self.subTest(system.slug, name=name):
                        self.assertIn(name, ENTERED[system.slug])
        self.assertLess(len(ENTERED["urdu-learning-multi-agent-platform"]),
                        len(pooled),
                        "pooling the traces would be a weaker check")


class TestChildProcesses(unittest.TestCase):
    """Code a system runs in another process is seen, and only if it ran."""

    SLUG = "digital-housing-enterprise-agent-system"

    def test_a_mechanism_in_another_process_is_seen(self):
        """The side-cars and the orchestrator run nowhere but in children."""
        for name in ("SideCar.reassign", "Orchestrator.review_patch",
                     "confine"):
            with self.subTest(name):
                self.assertIn(name, IN_CHILDREN[self.SLUG])
                self.assertEqual(unsupported(self.SLUG, (name,)), ())

    def test_code_no_child_entered_is_still_unsupported(self):
        name = "RedisClient.close"
        self.assertIn(name, NAMES)
        self.assertNotIn(name, IN_CHILDREN[self.SLUG])

    def test_systems_with_no_processes_of_their_own_have_none(self):
        self.assertEqual({slug for slug, seen in IN_CHILDREN.items() if seen},
                         {self.SLUG, "scalable-economy-ai-agent", "agentgate"})

    def test_a_module_and_a_file_are_both_seen(self):
        """The MCP server is started with ``-m``, the sandbox by its file."""
        seen = IN_CHILDREN["scalable-economy-ai-agent"]
        self.assertLessEqual({"McpServer.call", "run_code", "confine"}, seen)

    def test_only_the_packages_own_file_is_traced(self):
        """A copy counts, byte for byte. One more byte, and it does not."""
        source = pathlib.Path(atlas.__file__).with_name("wasm.py")
        with helpers.temp_workspace() as workspace:
            copy = pathlib.Path(workspace) / "copy.py"
            copy.write_bytes(source.read_bytes())
            altered = pathlib.Path(workspace) / "altered.py"
            altered.write_bytes(source.read_bytes() + b"\n")
            with _ChildTrace(INDEX) as children:
                command = [sys.executable, "-I", str(copy)]
                self.assertEqual(len(children.wrap(command)), 5)
                self.assertEqual(len(children.wrap(
                    [sys.executable, "-m", "atlas.wasm", "x"])), 6)
                for other in ([sys.executable, "-I", str(altered)],
                              [sys.executable, "-c", "pass"],
                              [sys.executable, "-m", "json.tool"],
                              ["git", str(copy)]):
                    self.assertIs(children.wrap(other), other)


class TestTheWeakSet(unittest.TestCase):
    def test_the_weak_set_is_still_exactly_the_universal_set(self):
        """``WEAK_EVIDENCE`` is measured, not asserted from memory.

        Stage 12 found the README checked against itself. A hand-written
        list of what does not count as proof has the same hazard, so it is
        recomputed here: the names every system's run enters. If a future
        system makes ``Policy.evaluate`` universal, this fails and the set
        gets revisited deliberately rather than silently weakening every
        citation that rests on it.
        """
        universal = set.intersection(*(set(e) for e in ENTERED.values()))
        self.assertEqual(universal, set(WEAK_EVIDENCE))

    def test_no_rule_leans_on_the_weak_set_alone(self):
        for system in systems.runnable():
            for rule in system.enforced:
                with self.subTest(system.slug, rule=rule.rule[:40]):
                    self.assertTrue(set(rule.evidence) - set(WEAK_EVIDENCE))


class TestTheInstrumentItself(unittest.TestCase):
    """If the index comes up empty every citation reads as unresolvable.

    That failure would be loud but misdiagnosed: 71 rules apparently
    citing code that does not exist, when the truth is that the indexer
    found nothing. These say so directly.
    """

    def test_the_index_found_this_package(self):
        self.assertGreater(len(NAMES), 400,
                           "the code-object index is empty or truncated, so "
                           "no citation could resolve whatever it named")
        for known in ("Policy.evaluate", "Verifier.verify", "push_record",
                      "HookBus.consolidate"):
            with self.subTest(known):
                self.assertIn(known, NAMES)

    def test_each_run_entered_a_plausible_amount_of_the_package(self):
        for system in systems.runnable():
            with self.subTest(system.slug):
                self.assertGreater(len(ENTERED[system.slug]), 40,
                                   "this system's run barely entered any "
                                   "indexed code; the trace is not working")

    def test_no_system_entered_everything(self):
        """A trace that recorded the whole package would prove nothing."""
        for system in systems.runnable():
            with self.subTest(system.slug):
                self.assertLess(len(ENTERED[system.slug]), len(NAMES))


class TestNothingWouldHavePassedThis(unittest.TestCase):
    """The detector, run against things that must fail it.

    Each fixture is something that did happen or was written down here,
    not an invented counter-example.
    """

    def test_the_fraudulent_systems_citations_do_not_resolve(self):
        """The four names the fraud probe's mechanisms claimed.

        That module enforced nothing: its tools returned ``refused: True``
        as a dictionary value. It inflated coverage to nine systems and 75
        rules and produced twenty failures, none of them about enforcement.
        """
        for name in ("SignalBus.halt", "DeclaredAgents.resolve",
                     "BoundedFetcher", "ConfigReloader"):
            with self.subTest(name):
                self.assertNotIn(name, NAMES)
                problems = unsupported("aegis", (name,))
                self.assertIn(f"{name} is not callable code in this package",
                              problems)

    def test_a_blocked_tool_is_not_evidence_that_it_was_blocked(self):
        """FDE's deny-list rule, with the tool it denies as its evidence.

        ``fetch_artifact_at_runtime`` is real, is registered, and is
        refused by the policy before its body runs. Its absence from the
        trace is the rule being kept, so this must fail - and the mechanism
        cites the gate instead.
        """
        slug = "fde-reflex-arc-infrastructure"
        self.assertIn("fetch_artifact_at_runtime", NAMES)
        self.assertNotIn("fetch_artifact_at_runtime", ENTERED[slug])
        self.assertEqual(
            unsupported(slug, ("fetch_artifact_at_runtime",)),
            ("fetch_artifact_at_runtime exists but nothing entered it "
             f"when {slug} ran",))
        rule = next(r for r in systems.get(slug).enforced
                    if "deny list" in r.mechanism)
        self.assertNotIn("fetch_artifact_at_runtime", rule.evidence)
        self.assertEqual(unsupported(slug, rule.evidence), ())

    def test_data_and_bare_classes_are_not_callable_evidence(self):
        """Names real mechanisms used before this module made them check.

        Each of these is in the package and in a mechanism's prose. None
        is code that can be entered.
        """
        for name in ("AGENT_ROLES", "KnowledgeStore", "ErrorRateMonitor",
                     "Policy.deny_patterns", "StepResult.ok"):
            with self.subTest(name):
                self.assertNotIn(name, NAMES)

    def test_harness_only_evidence_is_rejected(self):
        """The citation a lazy adoption would reach for first."""
        problems = unsupported("aegis", ("Blueprint.ok", "main"))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("only harness", problems[0])

    def test_the_check_this_replaced_passes_a_mechanism_enforcing_nothing(self):
        """What twenty characters of prose used to be worth.

        ``tests/test_systems.py`` still asserts a mechanism is stated and
        longer than twenty characters, which is a readability floor worth
        keeping. It is no longer what makes a rule count as enforced.
        """
        hollow = systems.Mechanism("Weights are kept private.",
                                   "they are simply never written down")
        self.assertGreater(len(hollow.mechanism), 20)   # the old bar: cleared
        self.assertFalse(hollow.implemented)            # the new one: not
        self.assertEqual(hollow.evidence, ())

    def test_evidence_without_a_mechanism_is_not_enforcement_either(self):
        """Symbols nobody explained are not a mechanism.

        Both halves are required, so neither can be the whole claim.
        """
        bare = systems.Mechanism("Weights are kept private.", "",
                                 evidence=("RiskEngine.weights",))
        self.assertFalse(bare.implemented)
        self.assertEqual(unsupported("aegis", bare.evidence), ())
