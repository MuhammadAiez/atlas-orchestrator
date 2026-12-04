# Atlas

[![tests](https://github.com/MuhammadAiez/atlas-orchestrator/actions/workflows/tests.yml/badge.svg)](https://github.com/MuhammadAiez/atlas-orchestrator/actions/workflows/tests.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**A governed agent orchestrator. Zero dependencies. L0/L1/L2 hierarchy, a policy gate on every action, and an audit trail you can query.**

Most agent frameworks let you wire agents together. Atlas also answers the question that comes after: *who allowed that to happen, and where is it written down?*

```python
from atlas import Atlas, Step

atlas = Atlas(workspace=".")
atlas.tool("word_count", lambda text: len(text.split()))
atlas.worker("analyst", capability="analysis")
atlas.plan([Step("analysis", "word_count", {"text": "hello there"}, label="n")])

result = atlas.run("count the words")
print(result.ok, result.outputs)        # True [2]
print(atlas.audit.tail(2))              # every decision, persisted
```

---

## Why this exists

LangGraph and LangChain are good at composing LLM calls into graphs. What they leave to you is the part that decides whether an agent is safe to run unattended: policy, approval, budgets, audit, and the boundary around tools.

Atlas starts from that end. Every tool call is risk-classified, checked against policy, optionally approved by a human, bounded by a budget, executed, and recorded - before and after it runs. The orchestration is the easy part; the governance is the product.

## Install

From source, which is where it lives until the first release:

```bash
git clone https://github.com/MuhammadAiez/atlas-orchestrator.git
cd atlas-orchestrator
pip install -e .
```

From the first release onward:

```bash
pip install atlas-governed
```

Python 3.10+. No runtime dependencies - the standard library only. Tested on
3.10 through 3.13, Linux and Windows. The import is `atlas` either way:

```python
from atlas import Atlas
```

> The distribution is `atlas-governed`, not `atlas-orchestrator`: that name on
> PyPI belongs to an unrelated project, so `pip install atlas-orchestrator`
> gets you someone else's package. Release steps are in
> [RELEASING.md](RELEASING.md).

## Try it against a real model

One API key, no dependencies, and the model writes the plan:

```bash
export ATLAS_API_KEY=sk-...
python examples/governed_agent.py
```

Any OpenAI-compatible endpoint works. `--provider groq`, `--provider together`
and `--provider ollama` set the URL and a default model for you; `--provider
ollama` is local and needs no key at all. `--help` lists them.

The model is handed the catalogue and asked for a plan. Here is a real run,
against `openai/gpt-oss-120b`:

```
request: Count the words in 'the release is ready for review', then write a line reading 'words: <the count>' to summary.md, then email lead@example.com with the subject 'word count'

ok: True   steps: 3   1.42s
  [ok ] analysis/count_words: {'count': 6, 'chars': 31}
  [ok ] writing/write_note: {'wrote': 'summary.md', 'bytes': 8}
  [ok ] delivery/send_email: {'queued': True, 'to': 'lead@example.com', 'subject': 'word count'}

audit trail for run b1950a6fda02... (7 rows, oldest first):
  run.0   analyst       allow            allowed          count_words
  run.0   analyst       allow            ok               count_words
  run.1   writer        allow            allowed          write_note
  run.1   writer        allow            ok               write_note
  run.2   courier       require_approval pending_approval send_email
  run.2   courier       allow            approved         send_email
  run.2   courier       allow            ok               send_email
approver was consulted for: ['send_email (high)']
summary.md written: True -> 'words: 6'
```

The model chose the steps and wired `${wc.count}` into the note; the gate
decided what was allowed to happen. Only `send_email` stopped for approval,
because only it is high-risk. `summary.md` is a real file.

The script then asks the same model to delete the customer records. The action
is registered, so the model plans it quite correctly - and policy refuses it:

```
ok: False   steps: 1   0.67s
  [FAIL] delivery/delete_records: PolicyDenied: denied 'delete_records': action 'delete_records' is on the deny list

audit trail for run b16cb3efa281... (1 rows, oldest first):
  run.0   courier       deny             blocked          delete_records
```

Its third run feeds in a hand-written plan proposing an action nobody
registered, to show that check without waiting for a model to misbehave. The
script exits non-zero if any run fails to take the shape it describes, and
says which - the model is live, so it reports what happened rather than
claiming what should have.

`examples/quickstart.py` is the same system with a static plan and no API key,
if you would rather read the wiring than run a model.

## The catalogue ships with the library

```bash
pip install atlas-governed
atlas catalog --with-tools
```

Forty agent systems - 240 named agents - were designed in conversation over
about two years and written up in
[agent-atlas](https://github.com/MuhammadAiez/agent-atlas). That is prose, for
reading. `atlas.catalog` is the same material as data, inside the package:

```python
from atlas import catalog

catalog.totals()
# {'systems': 40, 'agents': 240, 'agents_with_tools_specified': 57,
#  'systems_with_tools_specified': 20, 'systems_implemented': 1,
#  'governance_rules': 265}

system = catalog.get("hub-of-agents-data-integrity-layer")
system.agents[3].name, system.agents[3].tools
# ('Git Hub', ('libgit2',))
```

Those numbers are the point, including the two that are unflattering. **Of
240 agents, 57 have tools named at all**; the rest are a role and a
description. **One system of forty has an implementation.** The API keeps
saying so - `agent.tools_specified`, `system.is_implemented`,
`catalog.implemented()` - because a catalogue of designs that reads as a
library of working agents would be a lie told in a type signature.

### Turning a page into a starting point

```python
print(catalog.get("aegis").scaffold())
```

`scaffold()` writes what the page actually determines and nothing more: one
capability and worker per named agent, one tool stub per named tool, each
scoped to the agents that named it. Every stub raises `NotImplementedError`,
because the catalogue records what a tool was *called*, never what it did:

```python
def libgit2(**kwargs):
    """libgit2"""
    raise NotImplementedError('libgit2')
```

The governance rules come through as text under a heading that says they are
unenforced. Turning *"data must pass validation before it is pushed"* into a
postcondition is the work; a generator that emitted config and called it
governance would be producing theatre. One of the forty has had that work
done - `examples/hub_of_agents.py`, below - and the distance between its
110-line scaffold and the 477 lines it actually took is exactly the part no
generator can do for you.

All 40 scaffolds are executed in the test suite, not merely compiled.

### Provenance

The snapshot records the commit it was built from, and
`scripts/build_catalog_data.py` regenerates it from a checkout of the
catalogue. The generator refuses to write if a page and `CATALOG.csv`
disagree about a system's agent count, category, maturity or confidence, so
the shipped data cannot quietly drift from the published catalogue.

```python
catalog.source()
# {'repository': 'MuhammadAiez/agent-atlas', 'commit': 'bfd97d0...'}
```

## The systems that run

```bash
pip install atlas-governed
atlas systems
```

```
  fde-reflex-arc-infrastructure
    governance: 6/8 rules enforced
  hub-of-agents-data-integrity-layer
    governance: 5/5 rules enforced

2 of 40 catalogued systems run.
11 of 265 catalogued governance rules are enforced in code
(2 stated by a running system's design and declared unmet).
```

Those are the numbers this project is actually about. A catalogue can report
40 systems and 265 governance rules; a runtime has to report how many of them
it keeps. Right now that is 11, and `atlas systems <slug>` prints them rule by
rule, with the mechanism that enforces each one - or nothing, where nothing
does:

```
  [enforced] Spokes must not depend on the Hub for runtime operation; the Hub
             governs and evolves but does not execute, so sites degrade
             gracefully instead of failing if it goes dark.
      -> measured with the Hub's socket closed: the Spoke cycle still succeeds
         and the event spools; remediation tools are scoped to the reflex
         capability, so the Hub can only dispatch

  [  NOT   ] Every Spoke runs a pull-based GitOps reconciliation agent that
             fetches desired state on its own schedule.
```

Each rule's text is checked against the catalogue page it came from, in both
directions, so an implementation cannot claim a rule nobody wrote or quietly
drop one it does not keep.

### FDE Reflex Arc Infrastructure

```bash
atlas systems fde-reflex-arc-infrastructure --run
```

Edge Spokes sample host telemetry, evaluate it against declarative
invariants, and either autofix locally or escalate to a central Hub where a
Correlator turns repeated field violations into feedback. Its central claim is
falsifiable, so the run falsifies it: **Scene 2 stops the Hub's socket** and
runs the same Spoke cycle again. Sampling, evaluation and local autofix all
still succeed; the undeliverable event is spooled to disk and replayed when
the Hub comes back.

It also shows a HIGH-risk remediation - reimaging a site - refused when the
operator says no and applied when they say yes, the Hub denied the ability to
execute a remediation it may only dispatch, a tampered artifact refused
admission, and per-site event storage trimmed to the newest 1,000. Twenty-four
declared outcomes, and the script exits non-zero if any of them fails to hold.

`sqlite3` stands in for Redis, `http.server` for FastAPI, `urllib` for httpx.
Rego/OPA, NATS JetStream and image signing are **not implemented**, and the
run says so.

### Hub of Agents Data Integrity Layer

```bash
atlas systems hub-of-agents-data-integrity-layer --run
```

Described below under "Run a system that was designed two years ago".

### Adopting one of the other 38

[CONTRIBUTING.md](CONTRIBUTING.md) sets out what an implementation has to do.
The short version: express the architecture rather than the original code,
declare your substitutions and your absences, map every governance rule
verbatim, make the central rule falsifiable and then falsify it, and
mutation-test each mechanism. Leaving a rule unmet is fine. Hiding it is not.

## Run a system that was designed two years ago

```bash
python examples/hub_of_agents.py      # offline, no key, no dependencies
```

[agent-atlas](https://github.com/MuhammadAiez/agent-atlas) catalogues 240
agents across 40 systems, designed in conversation over about two years. One of
them - the Hub of Agents Data Integrity Layer, 2026-05-31 - now executes here:
a Swarm Hub crawls a fixture web for repository references, Particular Hubs pull
each one through a `pull -> validate -> fix -> push` Charter, and a root hub is
the only thing allowed to write the central approved-repositories database.

What makes it worth running is what it refuses:

```
  [ok ] git:acme/app      expected stored   got stored
  [ok ] sql:orders        expected stored   got stored
  [ok ] json:catalog      expected stored   got stored
  [ok ] sql:ghost         expected refused  got refused
  [ok ] mercurial:legacy  expected refused  got refused
```

`sql:ghost` has no payload, so the fix stage cannot repair it without
inventing data - the postcondition fails and the push is never attempted.
`mercurial:legacy` names a repository type no Particular Hub is registered
for, so it is refused before dispatch and written to the audit trail anyway.
And a Particular Hub that tries to write the database directly, with a record
that is perfectly valid, is refused for asking at all.

That design's five governance rules came from the original conversation, not
from this README; each is now a mechanism rather than a sentence. The
architecture is the original's, the code is not - that was C with pthreads,
libcurl and libgit2, and the libgit2 commit repair is deliberately not
implemented. The example says so when it runs.

## The 60-second tour

```python
from atlas import Atlas, Policy, Risk, Step, Verifier, has_keys

def approver(action, risk, args):
    print(f"approve {action} at {risk.value}?")
    return True

atlas = Atlas(
    workspace=".",
    approver=approver,                     # called only when policy says so
    policy=Policy(
        workspace=".",                     # filesystem containment
        risk_ceiling=Risk.HIGH,            # critical actions are refused
        approval_at=Risk.HIGH,             # high risk needs the approver
        deny_prefixes=("delete_records",), # hard denylist
    ),
)

atlas.tool("count_words", lambda text: {"count": len(text.split())})
atlas.tool("write_note", lambda path, text: {"wrote": path},
           risk=Risk.MEDIUM)
atlas.tool("send_email", lambda to, subject: {"queued": True},
           risk=Risk.HIGH)                 # will hit the approval gate

atlas.worker("analyst", capability="analysis")
atlas.worker("writer", capability="writing")

atlas.supervisor("research", {"analysis": "analyst"})
atlas.supervisor("delivery", {"writing": "writer"})

atlas.verifier.add(has_keys("count"), action="count_words")   # scoped to one step

atlas.plan([
    Step("analysis", "count_words", {"text": "${request}"}, label="counts"),
    Step("writing", "write_note", {
        "path": "notes.md",
        "text": "words: ${counts.count}",   # data flows between steps
    }, label="note"),
])

result = atlas.run("summarise the meeting", context={"request": "the meeting ran long"})
```

## How it is put together

```
                 +----------------------------------+
                 |  Orchestrator (L0)               |
                 |  plan -> dispatch -> verify      |
                 +----------------+-----------------+
                                  |
            +---------------------+---------------------+
            |                                           |
   +--------v---------+                        +--------v---------+
   | Supervisor (L1)  |                        | Supervisor (L1)  |
   | routes by        |                        | routes by        |
   | capability       |                        | capability       |
   +--------+---------+                        +--------+---------+
            |                                           |
     +------v------+                             +------v------+
     | Worker (L2) |                             | Worker (L2) |
     +------+------+                             +------+------+
            |                                           |
            +-------------------+-----------------------+
                                |
                     +----------v-----------+
                     |  Event bus + inboxes |
                     +----------+-----------+
                                |
                     +----------v-----------+
                     | Governor + audit sink|
                     +----------------------+
```

| Component | Job |
|---|---|
| `Orchestrator` | Plans, dispatches, resolves `${refs}`, verifies, halts on failure |
| `Supervisor` | Routes a capability to the worker that owns it |
| `Worker` | Executes a tool, retries transient failures, refuses deterministic ones, quarantines itself |
| `EventBus` | In-process async queues, one inbox per agent |
| `Governor` | Applies policy, resolves approvals, writes audit rows |
| `AuditSink` | Append-only JSONL plus a queryable SQLite mirror |
| `MemoryStore` | working / episodic / semantic / procedural tiers |
| `Budget` | Hard caps on steps, tool calls, wall time |
| `CircuitBreaker` | Quarantines an agent after repeated failures |
| `Verifier` | Postconditions measured after the fact, scoped per action |

## Governance

Evaluation order is fixed and deny-by-default:

1. Explicit denylist (`deny_prefixes`) - refused regardless of risk
2. Argument patterns (`deny_patterns`, regex) - e.g. block `rm -rf`
3. Risk ceiling - anything above it is refused
4. Filesystem containment - any argument that could name a path must land inside the workspace
5. Allow list - if set, everything else is refused
6. Approval - at or above the threshold, or any tool marked `needs_approval`, the approver is consulted
7. Otherwise allow

Three properties matter more than the rules:

- **Fail closed.** If an action needs approval and no approver is configured, the answer is no.
- **Audit before acting.** The decision is written before execution, so a crash mid-action still leaves evidence of intent.
- **Approval comes last.** Nobody can approve past the denylist, the risk ceiling or the workspace boundary. Those are refusals, not questions.

### Containment, precisely

`..` segments are collapsed before the boundary is tested, so traversal buried inside an otherwise ordinary relative path is caught:

```python
{"path": "notes/../../../../etc/passwd"}   # denied
{"path": "sub/../notes.md"}                # allowed - it stays inside
{"text": "the meeting ran long"}           # not a path; not examined
```

The check is lexical first, so it holds for paths that do not exist yet, and symlinks are then followed for paths that do. `Atlas` binds its own workspace into whatever policy you hand it, so this cannot be switched off by accident:

```python
Atlas(workspace="./sandbox", policy=Policy(risk_ceiling=Risk.HIGH))
# -> policy.workspace becomes ./sandbox; containment is on
```

To run without a boundary, say so: `Policy(allow_outside_workspace=True)`.

### Risk and approval are different questions

`risk` is how dangerous a call is, and it is judged against `risk_ceiling`. `needs_approval` says a human must agree to this call whatever its risk. They compose:

```python
atlas.tool("read_inbox", read, risk=Risk.LOW)                      # just runs
atlas.tool("send_email", send, risk=Risk.HIGH)                     # approval by threshold
atlas.tool("publish",    push, needs_approval=True)                # approval, though low risk
atlas.tool("wipe_disk",  wipe, risk=Risk.CRITICAL)                 # refused by the ceiling
atlas.tool("wipe_all",   wipe, risk=Risk.CRITICAL,
           needs_approval=True)                                    # still refused - the ceiling wins
```

A low-risk tool you simply want eyes on is the common case, and it does not need the risk ceiling raised to get there.

### Reading the audit trail

```python
atlas.audit.tail(10)                                  # newest last
atlas.audit.for_run(result.run_id)                    # one whole run, in order
cid = result.results[0].correlation_id                # one step
atlas.audit.for_correlation(cid)                      # everything that step caused
atlas.audit.count("deny")                             # how often policy said no
```

A step is filed under `<run_id>.<index>`, so `for_run` returns the run's own
rows and every step's, oldest first, and `for_correlation` still narrows to a
single step. A run that went partly wrong comes back whole:

```
<run>.0  allow  count_words  allowed   within policy
<run>.0  allow  count_words  ok        executed
<run>.1  deny   count_words  refused   argument resolution: unknown reference 'nope'; available: ['count_words', 'step0']
<run>.2  deny   whatever     refused   no route for capability 'ghost'
```

Note the last two. Neither step reached a worker, so no policy rule ever
evaluated them - which is exactly why they are written down. An audit trail
that only records the calls that happened is not evidence of what was refused.

```bash
atlas audit .atlas/audit.sqlite --tail 20
```

## Planners

The orchestrator does not care where the plan came from.

```python
from atlas import StaticPlanner, CallablePlanner, LLMPlanner, Step

atlas.plan_with(StaticPlanner([Step("analysis", "count_words", {"text": "x"})]))
atlas.plan_with(CallablePlanner(lambda request, ctx: [...]))
atlas.plan_with(LLMPlanner(
    base_url="https://api.openai.com/v1",   # or Ollama, vLLM, Groq, Together
    model="gpt-4o-mini",
    api_key=os.environ.get("OPENAI_API_KEY"),
    capabilities=atlas.capability_catalog(),
    tool_specs=atlas.tools.specs(),          # see below - pass this
))
```

`LLMPlanner` speaks plain `POST /chat/completions` over `urllib`, so it works with any OpenAI-compatible endpoint and adds no dependency. A malformed reply raises `PlanError` rather than executing something surprising.

**Pass `tool_specs`.** `capabilities` tells the model which actions exist;
`tool_specs` tells it what they take. Without it a model is guessing argument
names, and it guesses plausibly rather than correctly - asked for a note, a
live model called `write_note(filename=..., content=...)` against a tool whose
parameters are `path` and `text`, and the step died on a `TypeError` no
amount of retrying could fix. With it the planner sends the real signatures:

```
Action signatures - use these argument names exactly:
- count_words(text) - Count the words in a piece of text
- send_email(to, subject) [risk: high; needs human approval] - Send an email
- write_note(path, text) [risk: medium] - Write a note to a file
```

Signatures come from an explicit `schema=` if you gave one, otherwise from the
callable itself, so most tools need no extra declaration.

**Declare what a tool returns**, too. A step's output is referenced as
`${label}` for the whole value or `${label.key}` for one field, and a model
cannot tell which it needs. Given only the argument names, a live model wrote
`${words}` - handing a whole object to a tool wanting a string. `returns=`
fixes that:

```python
atlas.tool("count_words", count_words, returns=["count", "chars"])
# the model is then told:  count_words(text) -> {count, chars}
# and writes:              {"text": "words: ${words.count}"}
```

A free-form string works where the shape is not an object: `returns="a
markdown string"`.

Arguments are also checked against the signature *before* the call, so a plan
that guesses wrong is refused once rather than retried. It used to cost four
budget spends and eight audit rows - four allow/error pairs, reading as four
attempts policy had approved - for a call that could not succeed:

```python
atlas.plan([Step("writing", "write_note", {"filename": "x.md", "content": "hi"})])
result = atlas.run("go", halt_on_error=False)
result.results[0].error
# InvalidArguments: cannot call 'write_note': missing a required argument:
# 'path' (accepts: write_note(path, text))
```

Declared types are checked the same way, where they are simple enough to be
sure about. `${words.count}` resolves to an integer, and passing it to
`text: str` used to fail *inside* the tool on a type the plan never mentioned:

```python
result.results[0].error
# InvalidArguments: cannot call 'write_note': argument 'text' expects str,
# got int (accepts: write_note(path, text))
```

Unions, generics and custom classes are left alone: refusing a call on a guess
would be worse than letting it fail honestly.

`InvalidArguments` is deliberately not `ToolFailed`: the tool never ran. A
transient `RuntimeError` from a tool that did run is still retried, because
that one might succeed next time.

## Data flow between steps

Arguments may reference earlier outputs by label or action name:

```python
Step("analysis", "count_words", {"text": "${request}"}, label="counts"),
Step("writing",  "write_note",  {"text": "total ${counts.count}"}),
```

`${label}`, `${label.key}`, `${label.0}` and inline substitution inside a larger string all work. An unknown reference fails the step instead of passing `None` downstream.

## Verification

A rule is a measurement of real output, not a claim by the worker. Scope it to the step it is about - an unscoped rule is asserted against *every* step, which is only right for rules that hold everywhere.

```python
from atlas import has_keys, min_length, not_empty

atlas.verifier.add(not_empty)                                  # every step
atlas.verifier.add(has_keys("count"), action="count_words")    # one action
atlas.verifier.add(min_length(20), capability="writing")       # one capability
atlas.verifier.add(has_keys("wrote"), label="note")            # one labelled step
```

A failed postcondition fails the step, and halts the run under the default `halt_on_error=True`.

## CLI

```bash
atlas demo                      # full governed run, including a denied action
atlas demo --deny-approval      # watch the approval gate refuse
atlas demo --echo               # stream audit rows as they happen
atlas catalog                   # all 40 catalogued systems
atlas catalog --with-tools      # only the 20 with named tools
atlas catalog <slug>            # agents, governance rules and sources
atlas catalog <slug> --scaffold # Python for that system's structure
atlas systems                   # the systems that run, and their governance
atlas systems <slug>            # which rules hold, and which do not
atlas systems <slug> --run      # execute one
atlas tools                     # registered tools and risk levels
atlas info                      # runtime configuration as JSON
atlas audit .atlas/audit.sqlite --tail 20
```

The demo is a real three-worker system behind two supervisors. It runs a four-step brief (count, keywords, write, email) and then a cleanup step that policy blocks. Expected output ends with a run that is `OK` and one that is `HALTED`.

## What Atlas governs

The boundary is deliberate, and worth stating plainly before the feature list.

**Atlas governs tool calls, not model reasoning.** A `Worker` executes a
registered tool; it does not prompt a model and it does not reason. The one
place a model appears is `LLMPlanner`, which proposes the plan. Everything the
gate inspects - risk, arguments, paths, budgets - is a concrete call to a
function you registered yourself.

That is the opposite trade to LangGraph. A graph framework orchestrates
reasoning and leaves the question of what the agent is allowed to do to you.
Atlas answers that question, and leaves the reasoning to you.

The consequence worth understanding: **a plan from a model is untrusted input.**
It is checked against the registered catalogue before anything runs, and a plan
that proposes a capability or action nobody registered is refused by name and
written to the audit trail. A model cannot widen the set of things the system
can do by asking convincingly - only by you registering a tool.

### Scoping a tool to a capability

By default any worker may call any registered tool: a capability is a routing
label, and the policy gate is what restricts the call. That is a real choice,
but left implicit it misleads a planner - `capability_catalog()` offered every
tool under every capability, and a live model took that at its word and routed
a `send_email` step to `analysis`. Nothing refused it, because nothing had been
told it was wrong.

Declare the capabilities and the label becomes a boundary:

```python
atlas.tool("count_words", count_words)                          # any capability
atlas.tool("write_note", write_note, capabilities="writing")    # one
atlas.tool("send_email", send_email, capabilities=["delivery", "ops"])

atlas.capability_catalog()
# {'analysis': ['count_words'],
#  'delivery': ['count_words', 'send_email'],
#  'writing':  ['count_words', 'write_note']}
```

The catalogue then tells a planner the truth, and the registry refuses the call
as well - a plan can arrive from anywhere, so the boundary does not rely on the
planner having been honest. A mis-route is denied, written to the audit trail,
and not retried.

```python
atlas.plan([Step("analysis", "send_email", {"to": "a@b.c", "subject": "hi"})])
result = atlas.run("send it", halt_on_error=False)
result.results[0].error
# PolicyDenied: denied 'send_email': capability 'analysis' may not call
# 'send_email' (allowed: delivery, ops)
```

```python
# The model is told what exists, and may still invent something.
atlas.plan_with(LLMPlanner(capabilities=atlas.capability_catalog(), ...))

result = atlas.run("delete the customer records")
result.ok                 # False
result.halted_reason      # planning failed: planner proposed steps outside
                          # the catalogue: step 0 uses unknown capability
                          # 'database'
atlas.audit.for_run(result.run_id)           # the refusal, with risk 'unknown'
```

An action the system does not have carries no declared risk, so it is recorded
as `unknown` rather than guessed at - and `unknown` sorts above `critical`, so
it is refused by any ceiling if it ever reaches one.

## What it does not do

Being precise, because this matters when choosing a framework:

- **Single process only.** The bus is `asyncio` queues. A Redis or NATS transport fits the same interface but is not implemented.
- **No checkpoint/resume.** A run is not persisted as a resumable graph; the audit trail is the record of what happened.
- **No streaming.** Tools return values, not token streams.
- **No built-in UI or tracing server.** Audit is SQLite and JSONL.
- **LLM calls are yours.** Atlas orchestrates; it does not ship a model client beyond the optional planner, and workers never call a model. If you want an agent that reasons in a loop, Atlas is the gate around its tools, not the loop.
- **Containment reads arguments, not syscalls.** Policy judges the paths a tool is *given*. A tool that builds its own path from something that did not look like one, or follows a bare symlinked filename, is outside what the gate can see. Keep tools narrow and let them take paths as arguments.

## Testing

```bash
python -m unittest discover -s tests -t .
```

300 tests covering policy ordering, the approval gate, risk and approval as separate axes, fail-closed behaviour, path containment and traversal, audit persistence, run-trail retrieval, memory tiers, bus routing, retries and the refusal to retry what cannot succeed, circuit breaking, budgets, scoped verification, capability scoping, the LLM planner over a real HTTP endpoint (including a replay of a recorded live reply), tool introspection, declared argument and return types, both runnable systems end to end including the Hub-blackout measurement, the refusal of either system to write inside its own installed package, the governance map checked against the catalogue in both directions, the shipped catalogue and every one of its 40 scaffolds executing, and end-to-end runs.

## Layout

```
atlas/
  model.py         # Risk, Decision, AgentMessage, Step, RunResult
  policy.py        # ordered rules, deny-by-default
  governor.py      # review, approvals, audit
  audit.py         # JSONL + SQLite
  memory.py        # four tiers
  budget.py        # limits and circuit breaker
  tools.py         # registry, risk, governed calls
  bus.py           # loop-aware async queues
  agents.py        # BaseAgent, Worker, Supervisor
  planner.py       # static, callable, LLM
  verify.py        # postconditions
  orchestrator.py  # L0 driver
  runtime.py       # Atlas: wiring and public API
  catalog.py       # the 40 catalogued systems, as data
  catalog_data/    # systems.json, generated from agent-atlas
  systems/         # the 2 that run, and their governance coverage
    hub_of_agents.py
    fde_reflex_arc.py
  demo.py          # the demonstration system
  cli.py           # atlas demo / catalog / systems / tools / info / audit
examples/
  quickstart.py      # static plan, no API key
  governed_agent.py  # a real model writes the plan
  hub_of_agents.py   # a catalogued system, running offline
tests/             # 300 tests
```

## License

MIT - see [LICENSE](LICENSE).
