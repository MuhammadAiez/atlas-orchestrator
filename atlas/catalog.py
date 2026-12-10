"""The agent-atlas catalogue, as data.

Forty agent systems - 240 named agents - were designed in conversation over
about two years and written up as prose in a separate repository. This module
ships that material as a queryable snapshot, so a system can be read, filtered
and turned into a starting point in code rather than by hand:

    from atlas import catalog

    system = catalog.get("hub-of-agents-data-integrity-layer")
    print(system.name, len(system.agents), "agents")
    for rule in system.governance:
        print(" -", rule)

What this module is *not* is a library of working agents. The catalogue
records what was designed, and the designs were never executed; one of the
forty has an implementation, and ``implemented()`` returns exactly that one.
Of the 240 agents, the source conversation named tools for 57. Every count
here says which of the two it is, because the difference is the whole
distinction between a catalogue and a framework.

``System.scaffold()`` writes the structure a system implies - capabilities,
worker registrations, one stub per named tool - as Python you then fill in.
Every stub raises ``NotImplementedError``, and the governance rules come
through as text to be turned into mechanisms, never as mechanisms.
"""
from __future__ import annotations

import json
import keyword
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .errors import UnknownSystem

DATA = Path(__file__).resolve().parent / "catalog_data" / "systems.json"

__all__ = [
    "Candidate",
    "CatalogAgent",
    "Source",
    "System",
    "candidates",
    "categories",
    "find",
    "get",
    "implemented",
    "slugs",
    "source",
    "systems",
    "totals",
]


@dataclass(frozen=True)
class Source:
    """A conversation the system was recovered from."""

    conversation: str
    date: str


@dataclass(frozen=True)
class CatalogAgent:
    """One named agent on a catalogue page."""

    name: str
    role: str
    tools: tuple[str, ...]
    tools_text: str

    @property
    def tools_specified(self) -> bool:
        """Did the source conversation name this agent's tools at all?

        False for 183 of the 240 agents. A role without tools is a design
        note, not something that can be wired to anything.
        """
        return bool(self.tools)


@dataclass(frozen=True)
class System:
    """One of the forty catalogued systems."""

    slug: str
    name: str
    summary: str
    category: str
    maturity: str
    confidence: str
    agents: tuple[CatalogAgent, ...]
    architecture: str
    governance: tuple[str, ...]
    sources: tuple[Source, ...]
    implementation: str | None

    @property
    def is_implemented(self) -> bool:
        """Is there code that runs this system? True for one of the forty."""
        return self.implementation is not None

    @property
    def tools_specified(self) -> int:
        """How many of this system's agents have named tools."""
        return sum(1 for agent in self.agents if agent.tools_specified)

    def tools(self) -> tuple[str, ...]:
        """Every distinct tool named across this system's agents, in order."""
        seen: dict[str, None] = {}
        for agent in self.agents:
            for tool in agent.tools:
                seen.setdefault(tool, None)
        return tuple(seen)

    def registration(self, *, module: str | None = None) -> str:
        """The ``RunnableSystem`` entry for ``atlas/systems/__init__.py``.

        Every governance rule verbatim, each with an empty mechanism. The
        text has to match the catalogue page exactly, in both directions,
        or ``tests/test_systems.py`` fails - so generating it by hand was
        the one step where a rule could be reworded, shortened, or quietly
        dropped. Now it is copied.

        An empty mechanism means the rule is not kept. That is a legitimate
        answer and prints as ``[  NOT   ]``; a reworded rule is not.
        """
        return _registration(self, module)

    def scaffold(self, *, workspace: str = "./run") -> str:
        """Python for this system's structure, with the work left undone.

        What is generated is only what the page actually determines: one
        capability and worker per named agent, one tool stub per named tool,
        scoped to the agents that named it. The body of every stub raises
        ``NotImplementedError`` - the catalogue records what a tool was called,
        never what it did.

        The governance rules are emitted as text under a heading that says
        they are unenforced. Turning "data must pass validation before it is
        pushed" into a postcondition is the work; a generator that pretended
        to do it would be producing governance theatre.
        """
        return _scaffold(self, workspace)


def _identifier(text: str, *, prefix: str = "x") -> str:
    """A Python identifier from prose, e.g. 'Redis Pub/Sub' -> 'redis_pub_sub'."""
    cleaned = re.sub(r"\(.*?\)", " ", text)
    cleaned = re.sub(r"[^0-9a-zA-Z]+", "_", cleaned).strip("_").lower()
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        cleaned = prefix
    if cleaned[0].isdigit():
        cleaned = f"{prefix}_{cleaned}"
    if keyword.iskeyword(cleaned):
        cleaned = f"{cleaned}_"
    return cleaned


def _unique(name: str, taken: set[str]) -> str:
    candidate, index = name, 2
    while candidate in taken:
        candidate = f"{name}_{index}"
        index += 1
    taken.add(candidate)
    return candidate


#: Imported lazily inside the generator rather than at module import, so
#: catalog.py keeps not depending on the runtime.
def _orchestrator_name() -> str:
    from .runtime import ORCHESTRATOR_NAME
    return ORCHESTRATOR_NAME


def _wrap(text: str, indent: str, width: int = 72) -> list[str]:
    """Break a rule across lines as adjacent string literals.

    Adjacent literals concatenate to exactly the original text, so the
    verbatim check still passes on a rule too long for one line.
    """
    import textwrap

    room = width - len(indent) - 2
    pieces = textwrap.wrap(text, room, break_long_words=False,
                           drop_whitespace=False)
    if not pieces:
        return [f'{indent}""']
    # Rejoin check: the literals must reproduce the rule character for
    # character, or the registry text would differ from the catalogue.
    assert "".join(pieces) == text, "wrapping changed the rule"
    return [f"{indent}{piece!r}" for piece in pieces]


def _registration(system: System, module: str | None) -> str:
    module = module or f"atlas.systems.{_identifier(system.slug)}"
    out = [
        "# Paste into atlas/systems/__init__.py, then add it to _REGISTRY.",
        "# Rules are verbatim from the catalogue page; a test checks them in",
        "# both directions. Rewording is not allowed.",
        "#",
        "# A rule counts as enforced only with BOTH a stated mechanism and",
        "# evidence naming callables that run. Leaving either out means the",
        "# rule is not kept, which is allowed and prints as [  NOT   ].",
        "# tests/test_mechanisms_run.py resolves every name you put in",
        "# evidence and asserts it was entered while your system ran, so a",
        "# description on its own will not count. Name the function that",
        "# does the refusing - not a dataclass field, not a bare class, and",
        "# not the function your rule blocks, which never runs when the",
        "# rule is kept.",
        f"_{_identifier(system.slug).upper()} = RunnableSystem(",
        f"    slug={system.slug!r},",
        f"    module={module!r},",
        '    summary="",          # one sentence: what it does when it runs',
        "    substitutions=(),    # what you used instead of the original's stack",
        "    not_implemented=(),  # what you did not build, stated plainly",
        "    rules=(",
    ]
    if not system.governance:
        out.append("        # The source stated no governance rules.")
    for rule in system.governance:
        out.append("        Mechanism(")
        pieces = _wrap(rule, " " * 12)
        # The comma matters: without it the adjacent literals would absorb
        # the empty mechanism that follows, and Mechanism would be called
        # with one argument instead of two.
        pieces[-1] += ","
        out.extend(pieces)
        # Neither slot is pre-filled, for the same reason: a generated
        # mechanism would be a false claim, and generated evidence would
        # be a false claim the suite then checks against a real run.
        out.append('            "",         # <- the mechanism that keeps it')
        out.append('            evidence=()),  # <- the callables it rests on')
    out += ["    ),", ")"]
    return "\n".join(out) + "\n"


def _scaffold(system: System, workspace: str) -> str:
    capabilities: dict[str, str] = {}
    taken: set[str] = set()
    for agent in system.agents:
        capabilities[agent.name] = _unique(_identifier(agent.name, prefix="agent"),
                                           taken)

    # A tool is reachable from every agent that named it, and no others.
    tools: dict[str, dict] = {}
    tool_names: set[str] = set()
    for agent in system.agents:
        for tool in agent.tools:
            entry = tools.setdefault(tool, {
                "function": _unique(_identifier(tool, prefix="tool"), tool_names),
                "capabilities": [],
            })
            if capabilities[agent.name] not in entry["capabilities"]:
                entry["capabilities"].append(capabilities[agent.name])

    out: list[str] = []
    w = out.append

    w('"""')
    w(f"{system.name} - scaffold.")
    w("")
    w("Generated by atlas.catalog from the agent-atlas page for")
    w(f"{system.slug!r} ({SOURCE['repository']} @ {SOURCE['commit'][:8]}).")
    w("")
    w("This is structure, not an implementation. Every tool below raises")
    w("NotImplementedError: the catalogue records what each tool was called,")
    w("not what it did. Fill them in, then make each governance rule at the")
    w("bottom a mechanism - a policy, an approval, a postcondition, a")
    w("capability boundary - rather than a comment.")
    w('"""')
    w("from atlas import Atlas, Policy, Risk")
    w("from atlas.blueprint import Blueprint")
    w("")
    w("")
    w("# --- the rules this system is supposed to keep -------------------------")
    w("# Unenforced. Each one is yours to express as a mechanism; the runtime")
    w("# cannot keep a promise that exists only as a string.")
    if system.governance:
        w("GOVERNANCE = [")
        for rule in system.governance:
            w(f"    {rule!r},")
        w("]")
    else:
        w("GOVERNANCE = []  # the source conversation stated no governance rules")
    w("")
    w("")
    w("def blueprint():")
    w('    """What a run of this system must demonstrate.')
    w("")
    w("    One outcome per governance rule, which is a floor and not a")
    w("    target: one sentence of design usually needs several")
    w("    measurements, and no system built so far has answered a rule")
    w("    with fewer than one. Rename these, split them, add to them.")
    w("")
    w("    An outcome declared here and never answered fails the run. That")
    w("    is the point, and it is why this file prints the listing rather")
    w("    than a pass - nothing has been demonstrated yet.")
    w('    """')
    w("    bp = Blueprint(\"Blueprint outcomes\")")
    if system.governance:
        w("    bp.declare(")
        for rule in system.governance:
            w(f"        {rule!r},")
        w("    )")
    else:
        w("    # The source stated no governance rules, so there is nothing to")
        w("    # derive. Declare what your implementation demonstrates instead.")
    w("    return bp")
    w("")
    w("")
    if tools:
        w("# --- tools the source conversation named --------------------------------")
        for tool, entry in tools.items():
            w(f"def {entry['function']}(**kwargs):")
            w(f'    """{tool}"""')
            w(f"    raise NotImplementedError({tool!r})")
            w("")
            w("")
    else:
        w("# The source conversation named no tools for any agent in this system,")
        w("# so there is nothing to stub. Register your own with atlas.tool().")
        w("")
        w("")

    w("def refuse_until_you_decide(action, risk, args):")
    w('    """Refuses every approval request, deliberately.')
    w("")
    w("    An approver that returned True would hand you a gate wired open:")
    w("    a HIGH-risk action would run unattended and the run would report")
    w("    success. Deny-by-default is this library's principle and generated")
    w("    code is not an exception to it, so this says no and says so.")
    w("")
    w("    Replace it with a real decision - a prompt, a ticket, a rule. If")
    w("    this system has no risky action, nothing ever calls it.")
    w('    """')
    w("    print(f\"  [approval refused] {action!r} (risk {risk}): no approver \"")
    w("          f\"has been wired yet\")")
    w("    return False")
    w("")
    w("")
    w("def build(workspace=%r):" % workspace)
    w(f'    """Wire the {len(system.agents)} agents and '
      f'{len(tools)} named tools into an Atlas."""')
    w("    atlas = Atlas(workspace=workspace, policy=Policy(),")
    w("                  approver=refuse_until_you_decide)")
    w("")
    if tools:
        for tool, entry in tools.items():
            caps = entry["capabilities"]
            cap_arg = repr(caps[0]) if len(caps) == 1 else repr(tuple(caps))
            w(f"    atlas.tool({tool!r}, {entry['function']},")
            w(f"               risk=Risk.LOW, capabilities={cap_arg})")
        w("")
    for agent in system.agents:
        # Four of the catalogued systems name an agent "Orchestrator", and
        # the runtime's own orchestrator answers to that name on the bus. A
        # worker registered under it took the orchestrator's replies: the
        # step reported ok with no output, and the run timed out waiting for
        # itself. Atlas.worker refuses it now, so generated code must not
        # offer it - the suffix is what that error tells a human to do.
        name = agent.name
        if name == _orchestrator_name():
            w(f"    # Renamed: {_orchestrator_name()!r} is the runtime's own "
              f"agent on the bus.")
            name = f"{name}_role"
        w(f"    atlas.worker({name!r}, capability="
          f"{capabilities[agent.name]!r})")
    w("")
    w("    return atlas")
    w("")
    w("")
    w("if __name__ == \"__main__\":")
    w("    atlas = build()")
    w("    print(atlas.capability_catalog())")
    w("    print()")
    w("    print(blueprint().listing())")
    w("    atlas.close()")

    return "\n".join(out) + "\n"


@lru_cache(maxsize=1)
def _payload() -> dict:
    return json.loads(DATA.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def systems() -> tuple[System, ...]:
    """Every catalogued system, ordered by slug."""
    out = []
    for raw in _payload()["systems"]:
        out.append(System(
            slug=raw["slug"],
            name=raw["name"],
            summary=raw["summary"],
            category=raw["category"],
            maturity=raw["maturity"],
            confidence=raw["confidence"],
            agents=tuple(CatalogAgent(
                name=a["name"], role=a["role"],
                tools=tuple(a["tools"]), tools_text=a["tools_text"],
            ) for a in raw["agents"]),
            architecture=raw["architecture"],
            governance=tuple(raw["governance"]),
            sources=tuple(Source(conversation=s["conversation"], date=s["date"])
                          for s in raw["sources"]),
            implementation=raw["implementation"],
        ))
    return tuple(sorted(out, key=lambda system: system.slug))


def _index() -> dict[str, System]:
    return {system.slug: system for system in systems()}


def slugs() -> tuple[str, ...]:
    """Every system's slug, ordered."""
    return tuple(system.slug for system in systems())


def get(slug: str) -> System:
    """One system by slug, or ``UnknownSystem`` naming the near misses."""
    index = _index()
    if slug in index:
        return index[slug]
    close = [known for known in index if slug.lower() in known]
    raise UnknownSystem(slug, close)


def find(text: str | None = None, *, category: str | None = None,
         maturity: str | None = None, with_tools: bool = False
         ) -> tuple[System, ...]:
    """Systems matching every filter given.

    ``text`` is matched case-insensitively against the name, slug, summary and
    architecture. ``with_tools`` keeps only systems where at least one agent's
    tools were named - the ones there is anything concrete to build from.
    """
    found = systems()
    if text:
        needle = text.lower()
        found = tuple(s for s in found if needle in " ".join(
            (s.slug, s.name, s.summary, s.architecture)).lower())
    if category:
        found = tuple(s for s in found if s.category == category)
    if maturity:
        found = tuple(s for s in found if s.maturity == maturity)
    if with_tools:
        found = tuple(s for s in found if s.tools_specified)
    return found


def implemented() -> tuple[System, ...]:
    """The systems that have code that runs. Currently one of forty."""
    return tuple(system for system in systems() if system.is_implemented)


def categories() -> dict[str, int]:
    """Category -> number of systems, most populous first."""
    counts: dict[str, int] = {}
    for system in systems():
        counts[system.category] = counts.get(system.category, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def totals() -> dict[str, int]:
    """The figures that matter, including the unflattering ones."""
    all_systems = systems()
    agents = [agent for system in all_systems for agent in system.agents]
    return {
        "systems": len(all_systems),
        "agents": len(agents),
        "agents_with_tools_specified": sum(1 for a in agents if a.tools_specified),
        "systems_with_tools_specified": sum(1 for s in all_systems
                                            if s.tools_specified),
        "systems_implemented": len(implemented()),
        "governance_rules": sum(len(s.governance) for s in all_systems),
    }


def source() -> dict[str, str]:
    """Where this snapshot came from: repository and commit."""
    return dict(_payload()["source"])


SOURCE = _payload()["source"]


_MATURITY = {"specified": 1.0, "partial": 0.7, "concept": 0.4}
_CONFIDENCE = {"high": 1.0, "medium": 0.7}


@dataclass(frozen=True)
class Candidate:
    """A catalogued system that does not run yet, and why it ranks here."""

    system: System
    weight: float
    rules: int
    tools_named: int
    tools_shared: float

    @property
    def slug(self) -> str:
        return self.system.slug


def candidates() -> tuple[Candidate, ...]:
    """The systems that do not run yet, hardest-carrying first.

    Adopting a system is the project's unit of progress, and for a long
    while nothing in the tool said which to adopt next. The ranking lived
    in my reasoning, was re-derived by hand each time, and a contributor
    had no way to reach it. That is what this function is for.

    What it weighs, and why each term is here rather than the obvious one:

    * **Rules carried.** The point of adopting a system is adjudicating its
      governance, so the count of rules it states is the base. Ranking by
      *mean* rules per page instead has crowned a near-empty page three
      times in this project's history: a system stating one rule and
      enforcing it scores a perfect average.
    * **Whether tools are named.** A system whose agents name no tools has
      to have its tooling invented before any rule can be enforced against
      it. 17 of the systems that do not run are in that position. They are
      not excluded, because their rules are real, but they rank below a
      system that says what its agents actually call.
    * **Maturity and confidence**, as the catalogue records them. A concept
      page is a worse starting point than a specified one, and the
      catalogue already states which is which.
    * **Tools already built.** The fraction of a system's tools that some
      running system already provides. This term is nearly inert today and
      is kept because it is honest to show it: tool names across these 40
      systems barely overlap, so it almost never separates two candidates.
      Said plainly rather than hidden, so nobody mistakes the metric for
      more than it is.

    The weight is a guide to reading the list, not a verdict. A contributor
    who wants a smaller first contribution should take something further
    down, and the list is ordered so that choice is informed.
    """
    from .systems import slugs as running_slugs

    running = set(running_slugs())
    built: set[str] = set()
    for system in systems():
        if system.slug in running:
            built |= set(system.tools())

    found = []
    for system in systems():
        if system.slug in running:
            continue
        rules = len(system.governance)
        tools = set(system.tools())
        shared = len(tools & built) / len(tools) if tools else 0.0
        named = 1.0 if system.tools_specified else 0.0
        weight = ((0.35 + 0.65 * shared) * rules * (0.35 + 0.65 * named)
                  * _MATURITY[system.maturity]
                  * _CONFIDENCE[system.confidence])
        found.append(Candidate(system=system, weight=round(weight, 2),
                               rules=rules,
                               tools_named=system.tools_specified,
                               tools_shared=round(shared, 2)))
    found.sort(key=lambda c: (-c.weight, c.system.slug))
    return tuple(found)
