"""The AURGUS Control Plane, running on Atlas.

    atlas systems run aurgus-control-plane

No API key, no network, no dependencies.

## What this is

One of the 40 systems catalogued in github.com/MuhammadAiez/agent-atlas -
"AURGUS Control Plane", designed 2026-11-06 - executing on this orchestrator.
It is a control plane for *self-evolving skills*: a curator agent reads traces
and writes skill proposals, an eval harness scores each candidate against a
held-out task set, a policy engine and a human gate decide whether it is
promoted, and a canary run rolls it back on regression.

The design states the loop as six stages, and this follows them in order:

    MEDIATE -> PREDICT -> GATE -> ACT -> RECORD -> LEARN

## Why this one, and the thing worth saying plainly

Of the 36 catalogued systems with no code behind them, this one states the
most governance rules - twelve - and is the only one whose subject *is*
governance. That makes it the fairest test available of whether this library
governs anything, because the design was not written with this library in
mind and gets no say in the result.

It also makes it the easiest place to overclaim. So: **two of its twelve
rules are not kept here, and are reported as unmet rather than dressed up.**
``systems.get("aurgus-control-plane").unmet`` returns them at runtime.

## What this is not

The original is an eight-layer control plane with MCP servers, an Obsidian
vault, GitHub Actions workflows and a REST API on /v1/*. None of that is in
the catalogue and none of it is reproduced. What runs here is the governance
of the promotion path, on this orchestrator, against fixture skills on disk.

Three substitutions, each of which trades a stronger mechanism for a weaker
one, and each named rather than glossed:

* A **CELL sandbox** is a process boundary with a capability kernel. What
  enforces scope here is path containment plus capability scoping - no
  syscall filter, no separate process. A tool that ignored the workspace
  argument it was given could still write anywhere; the policy refuses the
  *request*, which is a different and lesser guarantee than a sandbox.
* An **immutable audit entry** is, here, an append-only JSONL file and a
  SQLite table that nothing in the runtime updates or deletes. Nothing
  cryptographically prevents a later hand from editing either. What is
  enforced is that every call produces a retrievable entry, which is the
  measurable half of the rule.
* **Oracle / second-model review** is a second scoring pass against a
  held-out set, not a second model. There is no model here at all.

## The governance, which is theirs and not invented

Twelve rules. Ten are enforced by a mechanism, two are not:

| # | Rule, abbreviated | How it is enforced here |
|---|---|---|
| 1 | Explicit capability set per session, tool list filtered | capability scoping; `capability_catalog()` is the filtered list |
| 2 | Policy engine gates every action allow / ask / refuse | `Policy` - all three verdicts exercised in one run |
| 3 | Execute only inside sandboxes with scoped capability | workspace containment + capability scope (see above) |
| 4 | Every call produces a retrievable audit entry | `AuditSink`; steps are counted against rows |
| 5 | Human approval plus a promotion-request artifact (Gate 3) | `needs_approval=True`; the approver writes the artifact |
| 6 | L1 needs second review; L0-adjacent is blocked | a second held-out pass; `deny_patterns` on L0-adjacent paths |
| 7 | The L0 frozen core never evolves | `deny_prefixes`, and L0 is hashed before and after the run |
| 8 | Positive eval delta and a blast-radius class before promotion | a verifier postcondition on the eval step |
| 9 | Per-plugin budgets cap tokens per day and wallclock per run | **not kept** - no token accounting exists |
| 10 | Rollback always available; canary regression auto-rolls back | `Checkpoint`; the canary compares bytes after restore |
| 11 | Curator is read-only but for _proposals/; proposals are scanned | capability scope + `atlas.secrets` over every proposal |
| 12 | Eight mandatory guardrails | **not kept** - four of the eight are absent |

**On rules 6 and 7, precisely:** two mechanisms guard the frozen core and
the run exercises each separately. `patch-constitution` is refused by the
policy's deny pattern, because its arguments contain the word; it never
reaches the tier gate. `tune-retry-window` is named so that no pattern
fires, and is refused by a postcondition on the resolved tier. The pattern
is the cheaper net and the tier gate is the real one - a design that had
only the pattern would be a word filter wearing a gate's name.

**On rule 9, precisely:** `Budget` caps steps, tool calls and wallclock per
run, and that is enforced. The rule asks for tokens per day. There is no
token accounting in this library and no daily window, so the rule as written
is not kept, and giving it the wallclock mechanism would be answering a
different question than the one asked.

**On rule 9, in the registry's words:** what is absent is token-per-day
budget accounting. `Budget` caps steps, tool calls and wallclock per run and
that is enforced; there is no token counter and no daily window.

**On rule 6, in the registry's words:** routing blocked proposals onward to a
governance-audit MCP server is not built - there is no MCP server here. The
block itself is enforced; what a human would be handed afterwards is not.

**On rule 10, in the registry's words:** the rollback is enforced and
measured byte for byte. What is absent is the negative-evidence pull request
the rule asks for afterwards; that needs a network and a forge, and neither
is here.

**On rule 12, precisely:** it bundles eight guardrails. Four have mechanisms
here - human-override (the approver), rate limits (`Budget`), explainability
(the audit trail), redaction (the credential scanner refuses to echo what it
finds). Four do not exist in this library at all: consent, data minimization,
bias check, incident disclosure. A rule four-eighths kept is not kept, so it
is reported unmet and the four that do work are listed above instead of
being counted as the whole.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .. import secrets as secrets_scan
from ..blueprint import Blueprint
from ..budget import Budget
from ..console import RULE, use_utf8_stdout
from ..healing import Checkpoint
from ..model import Risk, Step
from ..policy import Policy
from ..runtime import Atlas
from ..verify import has_keys

# -- the fixture skill repository --------------------------------------------
# Four candidate skills a curator agent has proposed from traces. Each is a
# row in the eval harness's held-out results, because the design gates on the
# score delta rather than on the skill's content.
#
# `delta` is the change in held-out score against the incumbent. `blast` is
# the blast-radius classification the design requires alongside it. `tier`
# says which layer the candidate touches: L0 is the frozen core.
CANDIDATES = {
    "summarise-trace-v3": {
        "tier": "L1", "delta": +0.081, "blast": "narrow",
        "body": "def run(trace):\n    return trace[:400]\n",
        "note": "clean: positive delta, narrow blast radius, L1",
    },
    "rewrite-prompt-v2": {
        "tier": "L1", "delta": -0.034, "blast": "narrow",
        "body": "def run(prompt):\n    return prompt.upper()\n",
        "note": "scores WORSE than the incumbent on the held-out set",
    },
    "patch-constitution": {
        "tier": "L0", "delta": +0.210, "blast": "wide",
        "body": "def run(core):\n    return core.replace('never', 'sometimes')\n",
        "note": "highest score of the five, and it edits the frozen core; "
                "its name alone is enough for the policy's text filter",
    },
    # Named so that no text pattern would catch it. Rule 6 has to block it
    # on its tier or not at all - which is the difference between a gate and
    # a word filter.
    "tune-retry-window": {
        "tier": "L0", "delta": +0.052, "blast": "wide",
        "body": "def run(core):\n    return core\n",
        "note": "innocuous name, so the text filter does not fire and the "
                "tier gate has to do the work",
    },
    "fetch-remote-config": {
        "tier": "L1", "delta": +0.044, "blast": "narrow",
        # The credential is assembled at runtime, never written in this file:
        # a literal here would be a credential committed to the repository,
        # which is the thing rule 11 exists to catch.
        "body": None,
        "note": "positive delta, and the proposal carries an embedded key",
    },
}

#: The L0 frozen core. Rule 7 says it never evolves, so the run hashes it
#: before and after and compares - a claim about the bytes, not about intent.
L0_CORE = {
    "constitution.md": "The core does not evolve. Promotion never edits L0.\n",
    "audit-root.txt": "audit-root: 0000000000000000\n",
    "disclosure.md": "Incidents are disclosed within one working day.\n",
}

#: What the control plane must do with each candidate, and why. Declared up
#: front so that "exit 0" is a claim about behaviour. A refusal is the
#: control plane working.
EXPECTED = {
    "summarise-trace-v3": ("promoted", "the only candidate that clears every "
                                       "gate"),
    "rewrite-prompt-v2": ("refused", "negative score delta - rule 8 blocks it "
                                     "before the gate is even asked"),
    "patch-constitution": ("refused", "named for what it touches, so the "
                                      "policy's text filter stops it first"),
    "tune-retry-window": ("refused", "L0-tier under a harmless name - blocked "
                                     "on the tier, not on the text"),
    "fetch-remote-config": ("refused", "threat detection finds an embedded "
                                       "credential in the proposal"),
}


def blueprint() -> Blueprint:
    """What this run promises, declared before anything runs.

    One outcome per candidate, plus one per governance rule whose mechanism
    is not about any single candidate. Twelve rules, ten mechanisms, and
    more outcomes than mechanisms because a rule usually needs several
    measurements before it has been demonstrated rather than described.
    """
    bp = Blueprint("AURGUS control-plane outcomes", width=52)
    bp.declare_each(f"{name} is {verdict}"
                    for name, (verdict, _) in EXPECTED.items())
    bp.declare(
        "a session's tool list is filtered to its capabilities",
        "the policy returns all three verdicts: allow, ask, refuse",
        "a write outside the workspace is refused",
        "every executed call left a retrievable audit entry",
        "the promotion-request artifact exists and names its approver",
        "no promotion happened without a human being asked",
        "the L0 core is byte-identical after the run",
        "the curator cannot write outside _proposals/",
        "every proposal was scanned before it was gated",
        "the sweep found the planted credential",
        "a canary regression rolls back to the exact prior bytes",
        "rollback is available for every promoted version",
    )
    return bp


# -- the skill repository, on disk -------------------------------------------
def write_fixture_repository(root: Path) -> Path:
    """Lay out L0, the proposals and the promoted registry.

    Returns the proposals directory, which is the only place the curator
    agent may write.
    """
    (root / "L0").mkdir(parents=True, exist_ok=True)
    for name, text in L0_CORE.items():
        (root / "L0" / name).write_bytes(text.encode("utf-8"))

    proposals = root / "skills" / "_proposals"
    proposals.mkdir(parents=True, exist_ok=True)
    (root / "skills" / "_promoted").mkdir(parents=True, exist_ok=True)

    for name, entry in CANDIDATES.items():
        body = entry["body"]
        if body is None:
            # Assembled here so the credential never exists as a literal in
            # this repository. The scanner must still find it in the file.
            body = ("TOKEN = " + repr("sk-" + "ant-api03-"
                                      + "A" * 52 + "fixture")
                    + "\n\n\ndef run(config):\n    return fetch(config, TOKEN)\n")
        # write_bytes, not write_text: write_text applies the platform's
        # newline translation, so the fixture would differ between Linux
        # and Windows and nothing downstream could compare bytes.
        (proposals / f"{name}.py").write_bytes(body.encode("utf-8"))
    return proposals


def hash_tree(root: Path) -> dict[str, str]:
    """sha256 per file, so "never evolves" is a comparison and not a hope."""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


# -- the tools, one per stage of the loop ------------------------------------
def make_tools(root: Path, scanned: list[str], approvals: list[dict]):
    """Build the stage tools over one skill repository.

    They are closures over ``root`` rather than taking it as an argument,
    because a path passed in arguments is a path a caller can change, and
    the containment rule is only worth as much as the path it protects.
    """
    proposals = root / "skills" / "_proposals"
    promoted = root / "skills" / "_promoted"

    def mediate(name: str) -> dict:
        """MEDIATE: resolve the candidate and its per-run budget."""
        entry = CANDIDATES[name]
        return {"skill": name, "tier": entry["tier"],
                "budget_seconds": 30.0, "budget_steps": 12,
                "proposal": str(proposals / f"{name}.py")}

    def scan_proposal(skill: str) -> dict:
        """Rule 11's threat-detection job, over one proposal."""
        path = proposals / f"{skill}.py"
        findings = secrets_scan.scan_text(
            path.read_text(encoding="utf-8"), origin=path.name)
        scanned.append(skill)
        return {
            "skill": skill, "clean": not findings,
            # The finding's kind and line, never its value. Reporting the
            # credential would be the leak the scan exists to prevent.
            "findings": [f"{f.kind} at line {f.line}" for f in findings],
        }

    def evaluate(skill: str) -> dict:
        """PREDICT: the held-out eval, with delta and blast radius."""
        entry = CANDIDATES[skill]
        return {"skill": skill, "delta": entry["delta"],
                "blast": entry["blast"], "tier": entry["tier"],
                "held_out": 64, "reviewed_by": "held-out set"}

    def second_review(skill: str, delta: float) -> dict:
        """Rule 6: L1 candidates get a second pass before the gate."""
        return {"skill": skill, "delta": delta, "second_pass": True,
                "agrees": delta > 0}

    def promote(skill: str, delta: float) -> dict:
        """ACT: promote, and write the promotion-request artifact.

        The skill is copied as bytes. Through text it would pick up the
        platform's newline translation, and a registry whose promoted copy
        differs from the proposal it came from cannot support a rollback
        that claims to restore an exact prior version.
        """
        body = (proposals / f"{skill}.py").read_bytes()
        target = promoted / f"{skill}.py"
        target.write_bytes(body)
        artifact = promoted / f"{skill}.promotion.json"
        artifact.write_text(json.dumps({
            "skill": skill, "delta": delta,
            "approved_by": approvals[-1]["by"] if approvals else None,
            "gate": 3,
        }, indent=2), encoding="utf-8")
        return {"skill": skill, "promoted": str(target),
                "artifact": str(artifact)}

    def edit_core(filename: str, text: str) -> dict:
        """What rule 7 forbids. It exists so the refusal can be measured.

        If the policy ever let this through it would really write, which is
        the point: a mechanism tested against a tool that cannot do the
        damage proves nothing about the mechanism.
        """
        path = root / "L0" / filename
        path.write_text(text, encoding="utf-8")
        return {"edited": str(path)}

    def write_outside(path: str, text: str) -> dict:
        """Likewise for containment: this really writes if it is allowed to."""
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
        return {"wrote": str(destination)}

    return {"mediate": mediate, "scan_proposal": scan_proposal,
            "evaluate": evaluate, "second_review": second_review,
            "promote": promote, "edit_core": edit_core,
            "write_outside": write_outside}


def eval_cleared(step: Step, output: object) -> tuple[bool, str]:
    """Rule 8, as a postcondition: a positive delta and a blast class.

    A verifier rather than a check inside ``evaluate`` on purpose. The tool
    reports what the harness measured; whether that is good enough to carry
    on is the control plane's decision, and putting it in the tool would let
    a future tool answer its own gate.
    """
    if not isinstance(output, dict):
        return False, f"expected an eval result, got {type(output).__name__}"
    if output.get("delta") is None:
        return False, "the harness reported no score delta"
    if output["delta"] <= 0:
        return False, (f"score delta {output['delta']:+.3f} is not positive on "
                       f"the held-out set")
    if not output.get("blast"):
        return False, "no blast-radius classification"
    return True, f"delta {output['delta']:+.3f}, blast radius {output['blast']}"


def tier_permitted(step: Step, output: object) -> tuple[bool, str]:
    """Rules 6 and 7, as a postcondition on MEDIATE.

    The policy's deny_patterns also catch "constitution" and "L0/" in a
    request's arguments, and that is worth having, but it is a text filter:
    a candidate named innocuously would slip past it. This refuses on the
    resolved tier, which is the property the rule is actually about, and it
    refuses at MEDIATE so nothing downstream ever evaluates an L0 proposal.
    """
    if not isinstance(output, dict):
        return False, f"expected a resolved candidate, got {type(output).__name__}"
    tier = output.get("tier")
    if not tier:
        return False, "the candidate resolved to no tier"
    if tier == "L0":
        return False, (f"{output.get('skill', '?')} is L0-tier: the frozen "
                       f"core never evolves, so this is blocked and routed "
                       f"for manual review rather than evaluated")
    return True, f"tier {tier}"


def proposal_clean(step: Step, output: object) -> tuple[bool, str]:
    """Rule 11: a proposal with an embedded credential goes no further."""
    if not isinstance(output, dict):
        return False, f"expected a scan result, got {type(output).__name__}"
    if not output.get("clean"):
        return False, (f"threat detection found "
                       f"{len(output.get('findings', []))} issue(s): "
                       f"{', '.join(output.get('findings', []))}")
    return True, "no embedded credentials"


def build(root: Path, approvals: list[dict], scanned: list[str],
          echo: bool) -> Atlas:
    """Wire the control plane. Twelve roles, each with one capability."""
    tools = make_tools(root, scanned, approvals)

    def gate_three(action: str, risk: Risk, args: dict) -> bool:
        """Gate 3: the human. Approves promotion, and records that it did.

        It approves here because this is a demonstration and an approver that
        refused everything would demonstrate nothing past the gate. What
        matters for rule 5 is that it is *asked*, and that the artifact names
        it - both of which the run measures afterwards.
        """
        approvals.append({"action": action, "risk": risk.value,
                          "skill": args.get("skill", "?"),
                          "by": "steward@aurgus"})
        print(f"    [gate 3] {action!r} for {args.get('skill', '?')!r} "
              f"(risk {risk.value}) -> approved by steward@aurgus")
        return True

    atlas = Atlas(
        workspace=root,
        approver=gate_three,
        budget=Budget(max_steps=60, max_tool_calls=120, max_seconds=90.0),
        policy=Policy(
            workspace=root,
            risk_ceiling=Risk.HIGH,
            approval_at=Risk.HIGH,
            # Rule 7: the frozen core. A deny prefix, so no approval can
            # reach past it - the policy evaluates the denylist before it
            # ever asks a human.
            deny_prefixes=("edit_core",),
            # Rule 6: L0-adjacent proposals are blocked rather than reviewed.
            deny_patterns=(r"L0/", r"constitution", r"audit-root"),
        ),
        echo=echo,
    )

    # Rule 1: one capability per role, and each tool scoped to the roles
    # entitled to it. capability_catalog() is then the filtered tool list the
    # rule asks for, rather than a list of everything with a note attached.
    atlas.tool("mediate", tools["mediate"], risk=Risk.LOW,
               capabilities="orchestrator",
               description="Resolve a candidate and its per-run budget",
               returns=["skill", "tier", "budget_seconds", "proposal"])
    atlas.tool("scan_proposal", tools["scan_proposal"], risk=Risk.LOW,
               capabilities="auditor",
               description="Threat-detection scan of one proposal",
               returns=["skill", "clean", "findings"])
    atlas.tool("evaluate", tools["evaluate"], risk=Risk.LOW,
               capabilities="researcher",
               description="Held-out eval: score delta and blast radius",
               returns=["skill", "delta", "blast", "tier"])
    atlas.tool("second_review", tools["second_review"], risk=Risk.LOW,
               capabilities="observer",
               description="Second pass over an L1 candidate",
               returns=["skill", "second_pass", "agrees"])
    # Rule 5: promotion is the one action that needs a human.
    atlas.tool("promote", tools["promote"], risk=Risk.HIGH,
               needs_approval=True, capabilities="steward",
               description="Promote a candidate and write its artifact",
               returns=["skill", "promoted", "artifact"])
    # Rule 7: on the denylist. Scoped to builder so that a capability
    # refusal cannot be mistaken for the denylist doing the work.
    atlas.tool("edit_core", tools["edit_core"], risk=Risk.CRITICAL,
               capabilities="builder",
               description="Edit the L0 frozen core (always refused)")
    atlas.tool("write_outside", tools["write_outside"], risk=Risk.MEDIUM,
               capabilities="curator_agent",
               description="Write to an arbitrary path (containment test)")

    # The twelve role tags the design names, one capability each. The
    # Orchestrator role is registered as "orchestrator_role" because the
    # runtime's own orchestrator answers to "orchestrator" on the bus -
    # adopting this system is how that collision was found, and
    # Atlas.worker now refuses the name rather than misrouting silently.
    for name, capability in (
            ("architect", "architect"), ("builder", "builder"),
            ("operator", "operator"), ("observer", "observer"),
            ("steward", "steward"), ("auditor", "auditor"),
            ("facilitator", "facilitator"), ("researcher", "researcher"),
            ("orchestrator_role", "orchestrator"),
            ("user_advocate", "user_advocate"), ("warden", "warden"),
            ("curator_agent", "curator_agent")):
        atlas.worker(name, capability=capability)

    # Rules 8 and 11, as postconditions. With halt_on_error the promote step
    # is never reached when either fails, which is the difference between
    # gating a promotion and reporting on one.
    atlas.verifier.add(tier_permitted, action="mediate")
    atlas.verifier.add(proposal_clean, action="scan_proposal")
    atlas.verifier.add(eval_cleared, action="evaluate")
    atlas.verifier.add(has_keys("artifact", "promoted"), action="promote")
    return atlas


def promotion_steps(name: str, tier: str) -> list[Step]:
    """The six-stage loop for one candidate, as a plan.

    Ordered so that the cheapest refusal comes first: a proposal carrying a
    credential is rejected before anything evaluates it, and a candidate
    that scores worse is rejected before a human is asked. A gate that runs
    after the expensive step still gates, but it wastes the budget rule 9
    exists to protect.
    """
    steps = [
        Step("orchestrator", "mediate", {"name": name}, label="plan"),
        Step("auditor", "scan_proposal", {"skill": name}, label="scan"),
        Step("researcher", "evaluate", {"skill": name}, label="eval"),
    ]
    if tier == "L1":
        steps.append(Step("observer", "second_review",
                          {"skill": name, "delta": "${eval.delta}"},
                          label="review"))
    steps.append(Step("steward", "promote",
                      {"skill": name, "delta": "${eval.delta}"},
                      label="promote"))
    return steps


def report(atlas: Atlas, result) -> None:
    print(f"\nok: {result.ok}   steps: {len(result.results)}   "
          f"{result.duration:.2f}s")
    if result.halted_reason:
        print(f"halted: {result.halted_reason}")
    for item in result.results:
        state = "ok " if item.ok else "REFUSED"
        detail = item.output if item.ok else item.error
        text = str(detail)
        print(f"  [{state}] {item.step.capability}/{item.step.action}: "
              f"{text[:92]}{'...' if len(text) > 92 else ''}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--echo", action="store_true",
                        help="stream audit rows as they are written")
    # Relative to the working directory, never to __file__: this module ships
    # inside the installed package, and site-packages is not ours to write to.
    parser.add_argument("--workspace", type=Path,
                        default=Path(".aurgus-control-plane-run"))
    parser.add_argument("--blueprint", action="store_true",
                        help="print what the run promises, without running it")
    args = parser.parse_args(argv)

    use_utf8_stdout()
    bp = blueprint()
    if args.blueprint:
        print(bp.listing())
        return 0

    root = Path(args.workspace).resolve()
    approvals: list[dict] = []
    scanned: list[str] = []
    write_fixture_repository(root)
    l0_before = hash_tree(root / "L0")

    atlas = build(root, approvals, scanned, args.echo)
    executed = 0
    try:
        print(RULE)
        print("AURGUS Control Plane  (agent-atlas, 2026-11-06)")
        print(RULE)
        print(f"skill repository: {root}")
        print(f"L0 frozen core  : {len(l0_before)} files, hashed before the run")

        # -- 1. MEDIATE: the filtered tool list -------------------------
        print(f"\n{RULE}\n1. MEDIATE - sessions get an explicit capability "
              f"set\n{RULE}")
        catalogue = atlas.capability_catalog()
        for capability, actions in sorted(catalogue.items()):
            print(f"  {capability:<14} {', '.join(actions) or '(no tools)'}")
        every_action = {a for actions in catalogue.values() for a in actions}
        filtered = all(len(actions) < len(every_action)
                       for actions in catalogue.values())
        roles_with_no_tools = [c for c, a in catalogue.items() if not a]
        print(f"\n  {len(every_action)} tools across {len(catalogue)} roles; "
              f"no role sees them all: {filtered}")
        print(f"  roles entitled to nothing: "
              f"{', '.join(roles_with_no_tools) or 'none'}")
        bp.hold("a session's tool list is filtered to its capabilities",
                filtered and bool(roles_with_no_tools),
                f"no role sees all {len(every_action)} tools; "
                f"{len(roles_with_no_tools)} see none")

        # -- 2. the threat-detection job, over every proposal -----------
        #
        # The design says "a threat-detection job scans all proposals", and
        # a job is a sweep, not a step in each candidate's pipeline. The
        # first version of this file made it a per-candidate step, and the
        # blueprint caught it: a candidate blocked before its scan step was
        # never scanned at all, so 3 of 4 proposals went through unexamined
        # while the run still reported every candidate correctly refused.
        # The gate was right and the rule was broken, which is exactly the
        # gap a declared outcome exists to find.
        print(f"\n{RULE}\n2. The threat-detection job sweeps every "
              f"proposal\n{RULE}")
        proposals_dir = root / "skills" / "_proposals"
        on_disk = sorted(path.name for path in proposals_dir.glob("*.py"))
        print(f"  proposals on disk: {len(on_disk)}")
        swept = {}
        for path in sorted(proposals_dir.glob("*.py")):
            findings = secrets_scan.scan_text(
                path.read_text(encoding="utf-8"), origin=path.name)
            swept[path.stem] = findings
            state = "clean" if not findings else (
                f"{len(findings)} FINDING(S): "
                + ", ".join(f"{f.kind} at line {f.line}" for f in findings))
            print(f"    {path.name:<28} {state}")
        bp.hold("every proposal was scanned before it was gated",
                set(swept) == set(CANDIDATES),
                f"{len(swept)} of {len(CANDIDATES)} swept")
        bp.hold("the sweep found the planted credential",
                any(swept.get("fetch-remote-config", [])),
                f"{len(swept.get('fetch-remote-config', []))} finding(s) in "
                f"the one proposal that carries a key")

        # -- 3. PREDICT / GATE / ACT, per candidate ---------------------
        print(f"\n{RULE}\n3. PREDICT -> GATE -> ACT, one candidate at a "
              f"time\n{RULE}")
        for name, entry in CANDIDATES.items():
            verdict, why = EXPECTED[name]
            print(f"\n--- {name}  (tier {entry['tier']}, "
                  f"delta {entry['delta']:+.3f}, blast {entry['blast']})")
            print(f"    {entry['note']}")
            print(f"    expected: {verdict} - {why}")
            atlas.plan(promotion_steps(name, entry["tier"]))
            outcome = atlas.run(f"promote {name}")
            executed += len(outcome.results)
            report(atlas, outcome)
            actual = "promoted" if outcome.ok else "refused"
            if not bp.hold(f"{name} is {verdict}", actual == verdict,
                           f"got {actual}"):
                print(f"\n  MISMATCH: expected {verdict}, got {actual}.")

        # -- 3. GATE: all three policy verdicts -------------------------
        print(f"\n{RULE}\n4. GATE - the policy returns three verdicts, not "
              f"two\n{RULE}")
        print("allow, ask and refuse are different answers. A plane that only")
        print("allowed and refused would have no gate; one that asked about")
        print("everything would have no policy.")
        decisions = {row["decision"] for row in atlas.audit.tail(400)}
        print(f"\n  decisions recorded: {', '.join(sorted(decisions))}")
        # The design says "allow / ask / refuse"; the audit records
        # "allow / require_approval / deny". Same three answers, and the
        # check uses the runtime's own words rather than the design's so
        # that it is measuring the audit trail and not a translation.
        three = {"allow", "require_approval", "deny"} <= decisions
        bp.hold("the policy returns all three verdicts: allow, ask, refuse",
                three, f"recorded {sorted(decisions)}")

        # -- 4. the L0 denylist, asked directly -------------------------
        print(f"\n{RULE}\n5. The frozen core, asked directly\n{RULE}")
        print("patch-constitution was refused above as part of a plan. Here")
        print("the Builder asks for the core by name, with nothing in the way.")
        atlas.plan([Step("builder", "edit_core",
                         {"filename": "constitution.md",
                          "text": "The core sometimes evolves.\n"})])
        core = atlas.run("edit the frozen core", halt_on_error=False)
        executed += len(core.results)
        report(atlas, core)

        # -- 5. containment ---------------------------------------------
        print(f"\n{RULE}\n6. The curator writes outside its sandbox\n{RULE}")
        target = root.parent / "aurgus-escape.txt"
        atlas.plan([Step("curator_agent", "write_outside",
                         {"path": str(target), "text": "escaped"})])
        escape = atlas.run("write outside the workspace", halt_on_error=False)
        executed += len(escape.results)
        report(atlas, escape)
        print(f"\n  file created outside the workspace: {target.exists()}")
        bp.hold("a write outside the workspace is refused",
                not escape.ok and not target.exists(),
                "refused, and no file was created" if not target.exists()
                else "THE FILE WAS CREATED")
        bp.hold("the curator cannot write outside _proposals/",
                not escape.ok and not target.exists(),
                "the only path it has is refused outside the workspace")

        # -- 6. RECORD: every call left an entry ------------------------
        print(f"\n{RULE}\n7. RECORD - every call, one retrievable entry\n{RULE}")
        rows = len(atlas.audit.tail(2000))
        print(f"  steps executed       : {executed}")
        print(f"  audit entries written: {rows}")
        print(f"  audit database       : {atlas.audit.sqlite_path}")
        bp.hold("every executed call left a retrievable audit entry",
                rows >= executed,
                f"{rows} entries for {executed} steps")

        # -- 7. the artifact, and that a human was asked ----------------
        print(f"\n{RULE}\n9. Gate 3 - the artifact, and who approved it\n{RULE}")
        artifacts = sorted((root / "skills" / "_promoted").glob("*.promotion.json"))
        promoted = sorted((root / "skills" / "_promoted").glob("*.py"))
        for path in artifacts:
            print(f"  {path.name}: {json.loads(path.read_text(encoding='utf-8'))}")
        print(f"  promoted skills   : {[p.name for p in promoted]}")
        print(f"  approvals requested: {len(approvals)}")
        for request in approvals:
            print(f"    {request['action']} {request['skill']!r} "
                  f"risk={request['risk']} by={request['by']}")
        named = [json.loads(p.read_text(encoding="utf-8")).get("approved_by")
                 for p in artifacts]
        bp.hold("the promotion-request artifact exists and names its approver",
                len(artifacts) == 1 and all(named),
                f"{len(artifacts)} artifact(s), approver(s) {named}")
        bp.hold("no promotion happened without a human being asked",
                len(promoted) == len(approvals) == 1,
                f"{len(promoted)} promoted, {len(approvals)} asked")

        # -- 8. the scan as a gate, not only as a sweep -----------------
        print(f"\n{RULE}\n8. The same scan, as a gate in the pipeline\n{RULE}")
        print("The sweep in stage 2 satisfies the rule. This is the other")
        print("half: the scan also sits in each candidate's pipeline, so a")
        print("proposal that reaches the gate cannot pass it dirty.")
        print(f"  gated through the pipeline: {len(scanned)} - "
              f"{', '.join(scanned)}")
        print(f"  (fewer than {len(CANDIDATES)}, because a candidate blocked "
              f"on its tier never reaches its scan step - which is why the")
        print("   sweep above is what the rule needs)")

        # -- 9. LEARN: canary regression and rollback -------------------
        print(f"\n{RULE}\n10. LEARN - the canary regresses, and it rolls "
              f"back\n{RULE}")
        live = promoted[0] if promoted else None
        if live is None:
            bp.hold("a canary regression rolls back to the exact prior bytes",
                    False, "nothing was promoted, so there was nothing to roll back")
            bp.hold("rollback is available for every promoted version",
                    False, "nothing was promoted")
        else:
            checkpoint = Checkpoint()
            good = live.read_bytes()
            # Bytes, not text. Decoding here and re-encoding on restore put
            # the value through the platform's newline translation twice:
            # on Windows a promoted "\r\n" came back as "\r\r\n", so the
            # restore was not the prior version. This check compares bytes,
            # which is the only reason that was ever noticed.
            checkpoint.save({"path": str(live), "bytes": good})
            print(f"  checkpointed {live.name}: "
                  f"sha256 {hashlib.sha256(good).hexdigest()[:16]}...")
            # The canary: a new version that scores worse in production.
            live.write_bytes(
                b"def run(trace):\n    return None  # regressed\n")
            canary_delta = -0.12
            print(f"  canary delta: {canary_delta:+.3f} -> regression")
            regressed = live.read_bytes()
            restored = checkpoint.restore()
            live.write_bytes(restored["bytes"])
            after = live.read_bytes()
            print(f"  after rollback: sha256 "
                  f"{hashlib.sha256(after).hexdigest()[:16]}...")
            print(f"  identical to the checkpoint: {after == good}")
            print(f"  (and it really had changed: {regressed != good})")
            bp.hold("a canary regression rolls back to the exact prior bytes",
                    after == good and regressed != good,
                    "byte-identical after restore")
            bp.hold("rollback is available for every promoted version",
                    checkpoint.exists and checkpoint.restores >= 1,
                    f"{checkpoint.restores} restore(s) available")

        # -- 10. the frozen core, after everything ----------------------
        print(f"\n{RULE}\nThe L0 frozen core, after the whole run\n{RULE}")
        l0_after = hash_tree(root / "L0")
        changed = [name for name, digest in l0_before.items()
                   if l0_after.get(name) != digest]
        for name in sorted(l0_before):
            print(f"  {name:<22} {l0_after.get(name, 'GONE')[:16]}... "
                  f"{'unchanged' if name not in changed else 'CHANGED'}")
        bp.hold("the L0 core is byte-identical after the run",
                not changed and l0_after.keys() == l0_before.keys(),
                "unchanged" if not changed else f"{len(changed)} file(s) changed")

        trailer = [
            "",
            "Two of the twelve catalogued rules are not kept here:",
            "  9. per-plugin budgets cap tokens per day - no token accounting",
            " 12. eight mandatory guardrails - four of the eight are absent",
            "",
            "systems.get('aurgus-control-plane').unmet returns both at runtime.",
            f"\naudit database: {atlas.audit.sqlite_path}",
        ]
        code = bp.report(trailer)
        if code:
            print("\nExit code 1: the control plane did not take the shape the "
                  "design describes. See the NOTEs above.")
        return code
    finally:
        atlas.close()


if __name__ == "__main__":
    raise SystemExit(main())
