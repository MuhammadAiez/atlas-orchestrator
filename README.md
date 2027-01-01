# Atlas

[![tests](https://github.com/MuhammadAiez/atlas-orchestrator/actions/workflows/tests.yml/badge.svg)](https://github.com/MuhammadAiez/atlas-orchestrator/actions/workflows/tests.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Try three of them now, with nothing to install:
[Is this job real?](https://muhammadaiez.github.io/atlas-orchestrator/is-this-job-real.html),
[Was it skill or luck?](https://muhammadaiez.github.io/atlas-orchestrator/was-it-luck.html) and
[What can my AI app do?](https://muhammadaiez.github.io/atlas-orchestrator/what-can-my-ai-do.html)**
What you paste there stays in your browser.

**[Eight free tools for you and your AI](https://muhammadaiez.github.io/atlas-orchestrator/)**:
[AgentGate](https://muhammadaiez.github.io/atlas-orchestrator/agentgate.html) checks what your AI apps do,
[sqlguard](https://muhammadaiez.github.io/atlas-orchestrator/sqlguard.html) what they ask your database,
[critpath](https://muhammadaiez.github.io/atlas-orchestrator/critpath.html) what a project plan promises,
[wellcheck](https://muhammadaiez.github.io/atlas-orchestrator/wellcheck.html) whether somebody who lives alone
is well, and [jobcheck](https://muhammadaiez.github.io/atlas-orchestrator/jobcheck.html) whether a job offer is real.
[recollect](https://muhammadaiez.github.io/atlas-orchestrator/recollect.html) finds what you once told
ChatGPT, Claude or DeepSeek, and with
[orchestra](https://muhammadaiez.github.io/atlas-orchestrator/orchestra.html) your old phones help your computer.
[luckcheck](https://muhammadaiez.github.io/atlas-orchestrator/luckcheck.html) says whether a trading idea was more
than luck. All of them are built on what follows, and come together:

```bash
pipx install atlas-governed
atlas try                                        # all eight at work, on made-up data
```

**A governed agent orchestrator. Zero dependencies. L0/L1/L2 hierarchy, a policy gate on every action, and an audit trail you can query.**

Most agent frameworks let you wire agents together. Atlas also answers the question that comes after: *who allowed that to happen, and where is it written down?*

It also answers it about itself. 193 of the 265 governance rules in its catalogue are enforced, and that is not a sentence someone typed in a README: a rule counts as enforced only when a profiler has watched the code it names run. Run `atlas systems` and the figure is recomputed in front of you; the test suite re-measures all 636 citations behind it on every run. The unflattering half is in [SPECIFICATION.md](SPECIFICATION.md), checked by the same tests.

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

## Demo

![atlas-orchestrator demo: a terminal walkthrough of a real run](demo/demo.gif)

Video version: [demo/demo.mp4](demo/demo.mp4)

## Why this exists

LangGraph and LangChain are good at composing LLM calls into graphs. What they leave to you is the part that decides whether an agent is safe to run unattended: policy, approval, budgets, audit, and the boundary around tools.

Atlas starts from that end. Every tool call is risk-classified, checked against policy, optionally approved by a human, bounded by a budget, executed, and recorded - before and after it runs. The orchestration is the easy part; the governance is the product.

## Install

```bash
pip install atlas-governed
```

Or from source, to run the tests:

```bash
git clone https://github.com/MuhammadAiez/atlas-orchestrator.git
cd atlas-orchestrator
pip install -e .
```

The latest published release is **0.26.0**, which runs 25 of the forty
catalogued systems and enforces 193 of their 265 governance rules. Every
figure below is read out of this source tree, so whenever the repository
runs more than the latest release, a clone shows more than an install does
until the next release goes out. [CHANGELOG.md](CHANGELOG.md) records what each release actually
contained, measured by installing it from PyPI rather than written from
memory, and `scripts/check_published.py` checks that record against PyPI.

Python 3.10+. No runtime dependencies - the standard library only. Tested on
3.10 through 3.13, on Linux, macOS and Windows. The import is `atlas` either way:

```python
from atlas import Atlas
```

> The distribution is `atlas-governed`, not `atlas-orchestrator`: that name on
> PyPI belongs to an unrelated project, so `pip install atlas-orchestrator`
> gets you someone else's package. Release steps are in
> [RELEASING.md](RELEASING.md).

## Protect the AI apps you already use

Claude Desktop, Cursor, VS Code and Claude Code start MCP servers with your
rights. AgentGate stands in between: it blocks what a policy does not allow,
keeps tools away from files of credentials, and writes every call down. This
needs no code and no key.

```bash
pipx install atlas-governed
agentgate        # what your apps start, and what is risky about it
agentgate on     # put the gate in front, and `agentgate off` undoes it
```

![What `agentgate on` prints](https://raw.githubusercontent.com/MuhammadAiez/atlas-orchestrator/main/docs/agentgate/on.svg)

It also says what they can do together. One helper that reads your files and one
that opens web pages are enough for a page to give your files away.
[Check yours in the browser](https://muhammadaiez.github.io/atlas-orchestrator/what-can-my-ai-do.html), with nothing to install.

[The guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/agentgate.md)
goes through it with pictures, and says what it cannot do.

## Let an AI read your database

`sqlguard` answers an AI app's questions to a SQLite or PostgreSQL database. It
runs nothing that changes data, refuses a query that would go through too much,
and puts marks such as `[EMAIL_1]` in place of names and addresses.

```bash
sqlguard check shop.db "DROP TABLE orders"     # refused, and why
sqlguard setup shop.db                         # how to add it to your app
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/sqlguard.md)
has pictures as well.

## Ask when a project will really be finished

`critpath` reads a plan from Microsoft Project or Primavera, plays it out
thousands of times with how long finished tasks really took, and says how
likely each date is, which tasks decide it, and what would win time.

```bash
critpath sample                                 # a plan to try it on
critpath forecast plan.xml --html report.html   # the odds, and a page
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/critpath.md)
says how far to trust it.

## Notice when a home is quiet for too long

`wellcheck` learns from the motion sensors in Home Assistant how long it is
usually quiet at each time of day in the home of somebody who lives alone. When
it is quiet for longer it asks them, and then calls the family until somebody
answers. There is no camera, and it needs the consent of who lives there.

```bash
wellcheck sample                                 # a made-up home to try it on
wellcheck check history.csv --door front_door    # how well it would have done
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/wellcheck.md)
has what it did in 24 real homes, and what it cannot do.

## Find what you once told an AI

`recollect` reads the files in which ChatGPT, Claude and DeepSeek give you your
own chats, keeps them on your computer, and finds things in them. Claude Code,
Claude Desktop and Cursor can ask it too, but not for what you marked private.
Passwords and keys that you once pasted are left out.

```bash
recollect sample                                 # a made-up year to try it on
recollect import chatgpt-export.zip              # your own chats
recollect find red cabin
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/recollect.md)
has how often it finds the right chat, and what it cannot do.

## Ask whether a job is real

`jobcheck` reads a job post or a recruiter's message from any site and says what
is wrong with it in its own words, what it leaves out and what to ask. It finds
text that a page hides, and orders that are meant for your AI. Claude Code,
Claude Desktop and Cursor can use it too.

```bash
jobcheck check                                   # paste a post, then Ctrl+D
jobcheck compare posts/                          # several, side by side
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/jobcheck.md)
has how many real scams it finds, and how many it does not.

## Let old phones help

`orchestra` shows a code. Each phone that scans it helps from its browser, with
nothing installed: together they make a folder of photos smaller, run a function
of yours over a long list, and say a sentence in the room where they are. It
learns how fast each phone is, checks what comes back, and does all of a sentence
or nothing.

```bash
orchestra shrink Pictures/                       # smaller copies, by all phones
orchestra play Pictures/ --conductor             # say what to do
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/orchestra.md)
has what it gains, and what has not been tried yet.

## Ask whether a trading idea was more than luck

`luckcheck` tests a rule, or somebody's list of trades, on old prices: against
simply holding, after fees, and against trades that know nothing. If you tried
many ideas it counts them all, and for an AI that asks it over MCP it counts by
itself. It is no advice.

```bash
luckcheck check prices.csv --hold "price > average(200)"
luckcheck trades prices.csv trades.csv
```

[Its guide](https://github.com/MuhammadAiez/atlas-orchestrator/blob/main/docs/luckcheck.md)
has how often it is wrong.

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

## Where this stands, and what finished means

25 of the 40 catalogued systems run. [SPECIFICATION.md](SPECIFICATION.md) is
the project's verdict on itself: what is built, what that is worth, and the
five conditions that would make it finished. Every figure in it is checked
by the test suite, including the ones that are unflattering.

If you want to add the twenty-sixth system, the tool will tell you which one is
worth taking on rather than leaving you to guess:

```bash
atlas catalog --next
```

It ranks the 15 that do not run by how much governance they carry,
discounted for tooling that would have to be invented first. Then
`atlas catalog <slug> --registration` writes the entry to paste in, with
the rules quoted verbatim from the catalogue. [CONTRIBUTING.md](CONTRIBUTING.md)
has the rest.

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
#  'systems_with_tools_specified': 20, 'systems_implemented': 4,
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
governance would be producing theatre.

Twenty-five of the forty have had that work done. The AURGUS control plane is the
clearest measure of what the generator is and is not for. It placed 1,327 characters of rule text verbatim in two files, and a
test confirms not one character changed on the way in - hand-transcription is
where a rule quietly becomes a paraphrase. It also mapped twelve agents to
twelve capabilities and declared one blueprint outcome per rule. What it
could not supply: the 2,040 characters of mechanism prose saying what
actually keeps each rule, the 780-line module, and the judgement that two of
the twelve rules are not kept here at all. The scaffold is a transcription
aid and a set of safe defaults, not a labour saver.

Two of those defaults are load-bearing. The approver it emits **refuses**:

```python
def refuse_until_you_decide(action, risk, args):
    print(f"  [approval refused] {action!r} (risk {risk}): no approver "
          f"has been wired yet")
    return False
```

It used to emit `approver=lambda action, risk, args: True`, which handed
every adopter a gate wired open - a HIGH-risk action marked
`needs_approval` ran unattended and the run reported success. Deny-by-default
is this library's principle and generated code was the one place it did not
apply. The other default is the blueprint: the scaffold declares one outcome
per governance rule and prints the listing rather than a pass, so a fresh
scaffold says plainly that nothing has been demonstrated yet.

All 40 scaffolds are executed in the test suite, not merely compiled.

### Provenance

The snapshot records the commit it was built from, and
`scripts/build_catalog_data.py` regenerates it from a checkout of the
catalogue. The generator refuses to write if a page and `CATALOG.csv`
disagree about a system's agent count, category, maturity or confidence, so
the shipped data cannot quietly drift from the published catalogue.

```python
catalog.source()
# {'repository': 'MuhammadAiez/agent-atlas', 'commit': '1fc0cac...'}
```

## The systems that run

```bash
atlas systems
```

The listing below is this source tree's. An installed 0.26.0 prints the
same twenty-five; [CHANGELOG.md](CHANGELOG.md) records what each earlier
release ran.

```
  aegis
    Six detectors behind one orchestrator, documented twice a week apart and run as both: a persistent agent with a deny-wins hook bus, a governed five-stage skill-evolution pipeline and a fenced broker, and an anti-abuse service that validates every client signal server-side, refuses raw biometrics, and withholds its own weights.
    governance: 16/16 rules enforced
  agent-engineering-concepts
    An agent that answers questions from a database: hooks keep personal data from the model, a critic and a turn limit end its loop, a person approves what is sent, and sqlguard lets nothing but small, reading queries through.
    governance: 10/10 rules enforced
  agentgate
    A firewall between an AI app and its MCP servers: it scans what the app would start, passes on only the calls a YAML policy allows, and logs each decision so that a change to it shows.
    governance: 10/10 rules enforced
  ai-care-companion
    A hub in the home of somebody who lives alone: it asks when it has been quiet for too long, sees a fall, and calls the family until a named person answers. Nothing is kept without consent, and taking that back destroys it. wellcheck does the watching, for any home with Home Assistant.
    governance: 8/8 rules enforced
  aurgus-control-plane
    A curator agent's skill proposals are swept for credentials, scored on a held-out set, gated by policy and a human, then promoted with evidence and rolled back on canary regression.
    governance: 10/12 rules enforced
  c-finance-ai-skills
    Agents that modernize and extend a C++ pricing library, whose every change must compile, pass its tests, obey the laws of option prices, keep the ABI and be measured before approval.
    governance: 8/8 rules enforced
  digital-housing-enterprise-agent-system
    Twenty agents, each a confined process on a permissioned message bus, design, engineer, draw, sell and secure a housing society from one brief, while side-cars move the work of any that stall.
    governance: 6/6 rules enforced
  dockerized-rag-records-agent
    Messy public PDFs are parsed into a SQLite records database, and a function-calling agent answers questions over it through one guarded sql_query tool behind an HTTP /query endpoint.
    governance: 5/5 rules enforced
  fde-reflex-arc-infrastructure
    Edge Spokes sample host state, autofix locally and escalate to a Hub that governs but does not execute.
    governance: 6/8 rules enforced
  financial-system-stack-agi
    Neural, symbolic and memory workers answer financial questions; a policy gate issues Allow, Escalate, Quarantine or Deny verdicts with a TTL, over a Safety invariant, six guardrail surfaces and a hash-chained event store.
    governance: 9/13 rules enforced
  hub-of-agents-data-integrity-layer
    Swarm and Particular Hubs pull, validate, fix and push repository data behind one Charter interface.
    governance: 5/5 rules enforced
  multi-agent-financial-trading-system
    Four agents watch four made-up markets, learn as they go, elect a leader and trade with made-up money. Then luckcheck tests what they earned, and does not call it skill. luckcheck is the part for everybody: would a trading idea have beaten simply holding, or was it luck?
    governance: 6/6 rules enforced
  nexus-personal-automation-system
    A mail butler for a real inbox over IMAP: it summarizes what matters, files newsletters and hands the rest to its person, and nothing takes effect until confirmed or stays if undone.
    governance: 8/8 rules enforced
  nexus-play-entertainment-graph
    Puzzles, mini-games and rooms chained through one activity graph: players report signed results over a loopback edge, developers' agents run as scoped, fuel-metered WebAssembly, and the graph is reweighted nightly from a hash-chained event log.
    governance: 8/8 rules enforced
  omni-agent-harness
    One agent through nine fixed stages - perceive, recall, plan, govern, act, verify, benchmark, learn, respond - over four SQLite memory tiers, with every tool call gated, risk-classified and audited with its arguments.
    governance: 8/8 rules enforced
  personal-memory-exocortex-protocol
    Memory as a state that something new can surprise. Five agents take in a morning's feeds, say what is new, try ten thousand ways for the best three, and propose what is more than 85% sure, once a day, to the one person who decides. recollect does the remembering, for what anybody ever told ChatGPT, Claude or DeepSeek.
    governance: 6/6 rules enforced
  phone-orchestra-under-laptop-command
    Old phones help a laptop with its work, and one spoken sentence is enough to begin. Each gets what it is fast enough for, what comes back is checked, and a wrong answer is done again by another. orchestra is the part for everybody: a phone scans a code, and its browser is the helper.
    governance: 5/5 rules enforced
  project-nexus
    A construction plan read every day, played out against how earlier projects went, with ways to win time that a manager approves at a desk behind a second factor. critpath does the reading and the odds, for any plan of yours.
    governance: 6/7 rules enforced
  real-time-agent-source-allocation-pipeline
    An allocation controller leases shared sources to a fleet of workload agents for sixty seconds at a time over HTTP, while a pipeline tests, builds and rolls the agents out from a versioned policy repository.
    governance: 8/8 rules enforced
  reddit-remote-skills
    Job posts that people saved become skills for an AI, and nothing is posted that its user has not read and approved. What a stranger wrote reaches a model without its orders, and a new set of signs goes back by itself if it is worse. jobcheck does the judging, for anybody who looks for work.
    governance: 8/8 rules enforced
  scalable-economy-ai-agent
    Two business skills as MCP tools: a model writes analysis code that is checked and confined before it answers a question about a table, and rewrites texts whose numbers and dates must all survive.
    governance: 4/4 rules enforced
  sovereign-agent
    One self-evolving agent polls three sources, remembers, believes and chooses through a softmax policy; its skills sit behind capability grants, and its trained graph network ships as a sandboxed WebAssembly module.
    governance: 7/7 rules enforced
  spim-agent-hub
    A central orchestrator decomposes a goal into tasks for ten specialist roles on a bus, a Governess validates every output before it is accepted, and failures are rectified before they propagate.
    governance: 18/20 rules enforced
  urdu-language-algorithms-multi-agent-platform
    One Superintendent backed by an LLM mind, seven domain supervisors and forty workers on one asynchronous bus.
    governance: 4/4 rules enforced
  urdu-learning-multi-agent-platform
    An L0 orchestrator, five named domain supervisors, an error monitor and four self-healing workers.
    governance: 4/4 rules enforced

25 of 40 catalogued systems run.
193 of 265 catalogued governance rules are enforced in code
(11 stated by a running system's design and declared unmet).

atlas systems <slug>              what holds and what does not
atlas systems <slug> --blueprint  what its run promises
atlas systems <slug> --run        execute it
```

Those are the numbers this project is actually about. A catalogue can report
40 systems and 265 governance rules; a runtime has to report how many of them
it keeps. Right now that is 193, and `atlas systems <slug>` prints them rule by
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

### Urdu Language Algorithms Multi-Agent Platform

```bash
atlas systems urdu-language-algorithms-multi-agent-platform --run
```

Forty-eight agents on one asynchronous bus, at the size the design states:
one Superintendent backed by a General Intelligence Mind, seven domain
supervisors, forty workers. That makes it a test of topology rather than of
throughput - one governor and one audit sink addressed by forty-eight
participants across three levels - and the run says so rather than implying
it measured load.

Its central claim is that error analysis is routed to the mind, so **the run
closes the mind's socket** and shows what comes back: a recovery plan
labelled `source='default'`, never attributed to a model that did not answer.
The retry policy is measured on the worker that serves the request - three
attempts, a 1:2:4 backoff ratio - and a fallback value is marked so it cannot
pass for a result. A refusal is not a fault: `PolicyDenied`,
`ApprovalRejected` and `InvalidArguments` return before any retry or fallback
runs, and are never sent off for a recovery plan.

Translation is **refused rather than stubbed**. The design lists it among the
workers' tasks, no model ships here, so `translate` raises instead of
returning plausible text. What Urdu work there is, is real: script detection,
Urdu-versus-Arabic discrimination by the letters Urdu has and Arabic does
not, caselessness and Extended Arabic-Indic digits are all checked against
`unicodedata` at runtime. Those are facts about Unicode, not claims about
language.

### Urdu Learning Multi-Agent Platform

```bash
atlas systems urdu-learning-multi-agent-platform --run
```

**Eleven agents run, not the designed 47-52.** The source names eleven and
states a total of roughly 47-52, of which 40-45 are L2 workers it never
names. Inventing thirty-six agent names to reach a headline figure would
break the catalogue's one rule, that nothing in it was invented. The
consequence is visible in the run: four of the five named supervisors have no
named worker and refuse rather than guess.

The rule worth running it for is self-healing that ends in death: an agent
whose heal fails is logged critical and **stops itself**, and the run then
asserts that the other ten keep serving and the platform still answers. A
rule about an agent dying cleanly is worth nothing if the platform dies with
it. The orchestrator's load balancing is checked the same way - one inbox is
skewed, and first-fit is shown to have picked differently, so "least-loaded"
is a measurement rather than a label.

### AURGUS Control Plane

```bash
atlas systems aurgus-control-plane --run
```

A control plane for self-evolving skills: a curator agent writes proposals
from traces, an eval harness scores each against a held-out task set, a policy
engine and a human gate decide whether it is promoted, and a canary run rolls
it back on regression. It follows the design's own six-stage loop - MEDIATE,
PREDICT, GATE, ACT, RECORD, LEARN.

Of the forty systems in the catalogue this one states the most governance
rules - twelve - and is the only one whose subject *is* governance, which
makes it the fairest test available of whether this library governs anything.
The design was written years before the library and gets no say in the result.

Five candidates go through the plane and four are refused, each by a
different mechanism, because a plane that refused everything for one reason
would prove much less:

| Candidate | Outcome | What stopped it |
|---|---|---|
| `summarise-trace-v3` | promoted | clears every gate; one human asked, one artifact written |
| `rewrite-prompt-v2` | refused | eval postcondition: score delta `-0.034` is not positive |
| `patch-constitution` | refused | the policy's deny pattern, on its arguments |
| `tune-retry-window` | refused | the tier gate - named innocuously, so no pattern fires |
| `fetch-remote-config` | refused | the credential sweep found an embedded key |

The last two are the ones worth looking at. `tune-retry-window` exists so the
L0 block cannot pass on a word filter: it is L0-tier under a harmless name,
and a postcondition on the resolved tier is what refuses it. And the frozen
core is not asserted to be safe - it is hashed before the run and compared
file by file after, including after a Builder asks to edit it by name and is
refused by the denylist, which the policy evaluates before it asks anyone.

Seventeen declared outcomes, and the script exits non-zero if any fails.

**Ten of the twelve rules are enforced; two are not, and it says so when it
runs.** Rule 9 wants per-plugin budgets capping *tokens per day*: wallclock
and step caps per run are enforced, but there is no token accounting, so the
rule as written is not kept. Rule 12 bundles eight guardrails, four of which
have mechanisms here and four of which do not exist at all. A rule half kept
is reported unmet:

```python
from atlas import systems
[rule.rule for rule in systems.get("aurgus-control-plane").unmet]
```

Path containment and capability scoping stand in for CELL sandboxes - the
policy refuses the *request* where a sandbox would confine the process.
Append-only JSONL and SQLite stand in for an immutable audit log; nothing
cryptographically stops a later hand editing either, so what is enforced is
that every call produces a retrievable entry. A second held-out pass stands
in for oracle or second-model review; there is no model here at all.

**Adopting it found a defect in the orchestrator.** Four of the forty
catalogued systems name an agent "Orchestrator", which is the name the
runtime's own orchestrator answers to on its message bus. A worker registered
under that name took the orchestrator's replies, and the step reported
success with its output silently dropped:

```
[ok ] orchestrator/mediate: None
```

With more workers registered it became a run-wide timeout waiting for itself.
A run that reports `ok` and quietly drops a result is the worst failure this
library can have, since every other mechanism here is a check whose answer
someone trusts. `Atlas.worker` and `Atlas.supervisor` now refuse the name
with an error that says what to use instead, the same refusal covers every
other way two agents could share one name, and the scaffold generator no
longer emits it.

### Adopting one of the other 28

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

## What a run promises, and what it exits

Every runnable system declares its outcomes before it runs, and
`atlas systems <slug> --blueprint` prints them without running anything:

```bash
atlas systems urdu-learning-multi-agent-platform --blueprint
```

```
Blueprint outcomes: 29 declared outcomes

  every named agent is running
  the named count matches the catalogue's 11
  ...
  and stays quiet on prose that merely looks key-shaped

Run it with --run; it exits non-zero unless every one of these 29 outcomes
is answered and holds.
```

That last sentence is the point, and it took a fix. The number these runs
printed used to be whatever executed. Silencing one scene - seven outcomes,
the whole no-embedded-credentials rule - produced this, and exit code 0:

```
all 22 blueprint checks held
```

Twenty-nine declared, twenty-two answered, one governance rule
undemonstrated, and the run called itself green while `atlas systems` went
on reporting 4 of 4 rules enforced. `atlas.blueprint` makes three things
mechanisms instead of conventions:

- An outcome answered but never declared **raises**. A check appended after
  its result is known is a description, not an expectation.
- An outcome answered twice **raises** - the second would hide the first,
  and a loop reusing a name hides every iteration but one.
- An outcome declared and never reached **fails the run**. A check that did
  not run is not a check that passed.

```
  [ok  ] a failed heal marks the agent critical    critical=True
  [FAIL] load balancing avoids the loaded worker   picked UrduWebScraper
  [GONE] the scan catches a credential             gone

7 DECLARED BUT NEVER REACHED: ...
A check that did not run is not a check that passed.
```

`[FAIL]` and `[GONE]` are deliberately different: a system that failed a
check and a system that never asked are not in the same condition.

## Retries, fallbacks, and what a refusal is not

A `Worker` retries what might succeed next time and refuses to retry what
cannot. `PolicyDenied`, `ApprovalRejected` and `InvalidArguments` return
immediately: retrying cannot change the answer, and retrying would log the
denial twice.

```python
atlas.worker("fetcher", capability="io",
             max_retries=3, retry_delay=0.1, retry_backoff=2.0,
             retry_max_delay=5.0, fallback=lambda action, args, err: None)
```

Delays are bounded exponential - `0.1, 0.2, 0.4 …` up to
`retry_max_delay` - and `retry_backoff` defaults to `1.0`, a constant delay,
so adding backoff did not silently change the timing of anything that was
already passing `retry_delay`.

The `fallback` is the part worth being careful about. It runs **only** after
the retries are spent on errors that might have gone either way, and it is
unreachable from the refusal branch above. A fallback that could fire on a
`PolicyDenied` would hand the caller a value the governor declined to
produce, and tell them it succeeded. When one does fire, the result carries
`fallback: True` and the error it stood in for, so it cannot pass for a real
answer:

```python
# {'output': None, 'fallback': True, 'fallback_after': 'TimeoutError: ...'}
```

A tool that decides something can refuse in its own terms. Raise a subclass of
`atlas.Refusal`, and the worker treats it as it treats a `PolicyDenied`:

```python
from atlas import Refusal

class OverTheLimit(Refusal):
    """This account may not move that much."""

def transfer(amount):
    if amount > 5000:
        raise OverTheLimit(f"{amount} is over 5000")
```

It is attempted once, never reaches the fallback, and is reported under its own
name. The audit row says `refused`, and the reply carries `refused: True`, so a
supervisor can tell a no from a fault without knowing the exception. Any other
exception is still retried.

The Financial System Stack is why this exists. Its gate quarantined an answer
on attempt one, and attempt two failed on the state attempt one had consumed,
so the caller saw a `KeyError` where the refusal should have been. Marking the
refusal does not make a tool safe to repeat after a real fault. One that
consumes its input or moves money should still be on a worker with
`max_retries=0`, as that system's is.

## Self-healing that can admit defeat

`atlas.healing` is the mechanism behind two of the catalogued designs: an
agent that counts its own failures, asks a mind what to do, and checkpoints
state it can return to.

```python
from atlas.healing import GeneralIntelligenceMind, SelfHealingAgent

mind = GeneralIntelligenceMind(base_url="http://localhost:11434/v1",
                               model="llama3",
                               api_key_env="OLLAMA_API_KEY",
                               default_action="quarantine")

plan = mind.analyze_error("fetcher", "TimeoutError: upstream",
                          history={"failures": 3})
plan.action, plan.source       # ('retry', 'mind') - or (…, 'default')
```

The key is read from `os.environ` at call time, under the name you give, and
there is no default value to fall back on.

Two properties matter more than the feature. **A plan is never attributed to
a model that did not answer**: if the endpoint is unreachable, the returned
plan is labelled `source="default"` and says so in its reason, rather than
quietly presenting local logic as the mind's verdict. And **a checkpoint is
deep-copied**, so mutating live state afterwards cannot reach backwards into
the checkpoint and turn the restore into a silent no-op. Restoring without a
checkpoint refuses rather than inventing state.

```python
agent = SelfHealingAgent("fetcher", bus, heal_after=1, critical_after=3)
agent.checkpoint.save({"cursor": 10})
agent.recover_state()          # True; False when nothing was checkpointed
```

`go_critical()` clears the running flag and stops the agent's task. That is
the designed behaviour for a heal that keeps failing, and the systems that
use it assert the platform keeps serving afterwards - a rule about one agent
dying cleanly is worth nothing if everything dies with it.

## The credential check

Five of the forty catalogued designs state the same rule in nearly the same
words: keys come from the environment, never from the source. It is the most
repeated governance rule in the catalogue, which is why it is a library
module rather than one system's internal detail - and the one mechanism here
worth running against code this project did not write.

```bash
atlas secrets                  # the installed atlas package
atlas secrets src/             # a tree of your own
```

```
1 embedded credential(s) in src/:

  src/client.py:12: provider (sk-): a string literal carries the 'sk-' prefix
                    and is 51 characters long
```

It exits non-zero when it finds one, and the value is never printed - the
finding carries the file, the line and the shape, so it cannot copy the key
into a CI log.

The check is an AST walk, not a regex over text, because the distinction is
syntactic:

```python
api_key_env = "OPENAI_API_KEY"   # a variable name. Fine.
api_key     = "sk-..."           # a value. Not fine.
```

A scanner that flags the first is a scanner nobody runs twice, and a scanner
nobody runs enforces nothing. `atlas.secrets.assert_clean()` is the same
check as an assertion, for a test of your own:

```python
from atlas import secrets

secrets.assert_clean("src")      # raises with the findings, or returns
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
atlas catalog <slug> --registration # its registry entry, rules verbatim
atlas catalog --next            # which of the 28 that don't run to take on
atlas systems                   # the systems that run, and their governance
atlas systems <slug>            # which rules hold, and which do not
atlas systems <slug> --blueprint # what its run promises, without running it
atlas systems <slug> --run      # execute one
atlas secrets [path]            # scan Python source for embedded credentials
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

**2381 tests covering policy ordering**, the approval gate, and the rest of
what follows. The groups below name what is asserted rather than what is
merely touched, because a list of subjects is not evidence that any of them
is checked.

**The runtime's governance.** Risk and approval as separate axes,
fail-closed behaviour, path containment and traversal, capability scoping,
scoped verification, budgets, and circuit breaking.

**Failure handling.** Retries, and the refusal to retry what cannot
succeed. Bounded exponential backoff. Fallbacks, and the refusal to let one
paper over a refusal. Self-healing with deep-copied checkpoints, so a later
mutation cannot reach backwards and make the restore a no-op.

**Audit, memory and the bus.** Audit persistence, run-trail retrieval, and
the audit trail's two query paths asserted to return the same row shape.
The four memory tiers. Bus routing, the reserved orchestrator name and
every other way two agents could share one, and the bus's refusal of a
second holder for any name at all - including the one case where that
claim lapses.

**Tools and types.** Tool introspection, declared argument and return
types, the resolvability of the public type annotations, and the refusal of
an assignment to a constructor keyword that nothing would read.

**Secrets and the planner.** The credential scanner on both halves of its
job, and the LLM planner over a real HTTP endpoint, including a replay of a
recorded live reply.

**All twenty-five systems, end to end.** The Hub-blackout and mind-blackout
measurements, each taken with the socket actually closed. The AURGUS
control plane's five candidates, each refused by a different mechanism. The
SPIM hub's 23 catalogued agent names checked against the ten roles they
collapse to, and the half of its rule 7 that nothing applies. The Omni
harness's seven named shell-denylist patterns checked in both directions,
so a denylist cannot pass by denying everything, and its twelve mechanisms
each broken in turn to confirm the run notices. The shell it spawns is
asserted to be the platform's own on both branches rather than a fixed
path, which is what every Windows CI job caught when the first draft
hard-coded one. AEGIS's five rules that an empty program would also satisfy
- no raw biometrics collected, no weights disclosed - are each proved
instead by an attempt that is refused, with the engine's coefficients
asserted to be real so that privacy is not kept by having nothing to
disclose, and the one place that states which five those are is checked
against the tests that cover them. The Financial System Stack's policy gate
reaches all four verdicts, Allow, Escalate, Quarantine and Deny. An
approval is shown to lapse on a context change and on its TTL. The red-team
kernel is run against a deliberately weakened stack to show it can find
something, and its four unmet rules are held to the module docstring that
says why no code here can keep them. The Source Allocation Pipeline's
controller and sources are real HTTP servers. Twelve agents ask for one
source at once and exactly three are granted, and every defect in the
agent code is offered to the CI stage and refused before build. The RAG
Records Agent reads three messy PDFs back into 1,260 records that match
what was printed, one for one. Its stand-in model is wrong on purpose, and
each of the five rules is shown catching the mistake it exists for. The
Sovereign Agent's Deploy is denied until its grant arrives, and five hostile
plugins are each refused for their reason before any of their code runs.
Its trained graph network is compiled to WebAssembly, and the sandbox's
logits equal the Python model's bit for bit. Node.js's engine runs the same
bytes in the tests and agrees. The Nexus Play graph's agents are WebAssembly
modules too, run in the same sandbox, which now lives in the library. Four
hostile agents are each refused at install for their reason: an import
outside its scopes, a scope it never uses, an unknown scope, and WASI. An
agent that never returns is stopped at exactly its fuel, and V8 makes the
same host calls as the sandbox for every agent the run hosts. A forged
result, a replayed nonce and a result for another node each leave the
session where it was, and a purchase counts only when the event log holds
the agent's offer at that price. The Digital Housing Enterprise's 20 agents
run as 27 processes of their own. A confined process tries twenty-one ways out
and is refused each one. A designer that hangs and an analyser that dies have
their tasks finished by replicas, and a late result does not count. A patch
that changes nothing is caught by the re-scan. The frame analysis is held to
closed-form beams and to OpenSees's figures for the same six houses. The bus
and the Redis cluster are checked with `redis-cli` and a real `nats-server`
where those are installed. The Scalable Economy agent's code check is tried
with 29 ways of breaking its instructions, and its fact check with 30 changed
figures and 22 that only look changed. Its stand-in for pandas gives the
answers pandas gave, and its MCP server and client are run against the
official SDK where that is installed. The C++ Finance skills' compiler is held
to `clang++` and `g++` where they are installed: they accept and refuse the
same programs, and random functions give the same bits. libFuzzer finds the
two faults the system's own fuzzer finds, and V8 accepts every module. A fault
is planted against each gate a change must pass, and against each law of option
prices. The answers and alerts of `atlas.telemetry` are the ones Prometheus
gave for the same samples. The Nexus agent is given nine kinds of tool call a
mail could talk its model into, and its mail connection seventeen commands it
may not send. A confirmed task is stopped at every point where a crash could
fall, and the next start puts the desk back each time. The mail server it
meets answers as Dovecot does, and Dovecot itself is used where installed.
`atlas.yaml` agrees with PyYAML or refuses. AgentGate's proxy is put between a
client and a server that the test plays itself, and between the official MCP
SDK's client and a server where the SDK is installed. Its fuzzers are shown to
notice a parser and a policy engine that are broken on purpose. It is turned on
and off for a made-up person with three apps, and each file has to come back to
the character. The guides' pictures are drawn again and compared. The SQL guard
is given queries that SQLite and PostgreSQL read differently, and a PostgreSQL
server of the tests' own and Redis where they are installed. A server that lies
about a login learns no password. Every HTTP server here is asked by a client
that is slow, and none may answer before it has read. Plans are read from files
that MPXJ wrote, and have to give the dates that MPXJ worked out. The odds of
`critpath` are held to made-up buildings whose crews keep to a known truth. The
encryption is held to its standard's own examples, and the sign-in to Node's
certified provider where that is installed. The watch over a home is given days
without waiting for them, and a stand-in for Home Assistant that speaks as the
real one did, and breaks its messages off. Exports of chats are read in every form in which the
three have written them, with branches, circles and gaps. Job posts are given
with every trick that hides words from the eye, and with text that is made to
keep a search busy for ever. Phones that lie, answer nonsense, go dark or do not
know the secret are sent to the orchestra, and its codes are compared with those
that another program makes. luckcheck is given prices in which nothing can be
known, and prices in which something can. The website is built again and
compared, and may load nothing from anywhere else. Text made to
slow a pattern down is redacted in the time its length takes. This project's
own workflows are held to the supply-chain check that a release goes through.

**Claims checked against something other than this repository.** Every
other check here compares this tree with itself, so the changelog's record
of what each released version contained is checked against the version in
this tree offline, and against PyPI itself by `scripts/check_published.py`.
No system may write inside its own installed package.

**Claims about the claims.** The governance figures printed in this README
are checked against the ones the code reports, and the same for the figures
in CONTRIBUTING.md and for `atlas.systems`' own docstring. Every fraction
word in the prose of both is checked against the real share, so "a fifth"
and "four fifths" cannot go stale the way the retired coverage tripwire
did. Every blueprint outcome in every system is parsed to confirm its
condition reads something the run computed rather than a constant compared
with itself. Every rule reported as enforced names the callables it rests
on, each resolved against the package and then asserted to have been
entered while that system ran, so the coverage figure counts citations that
execute rather than descriptions longer than twenty characters. A system that
starts processes of its own is traced inside them too. The tool a
deny rule blocks is kept as a fixture that must fail that check: a refused
tool never runs, so its absence from the trace is the rule being kept. The
names every run enters, which therefore prove nothing on their own, are
recomputed from the runs rather than written down. The registration the
generator hands an adopter is checked against the definition of enforced
field by field, and filled in exactly as its own comments instruct it has
to reach enforced - because the stage that made evidence mandatory left
that generator offering a single slot, and a contributor following it got
every rule reported unmet. Each wiring-time error message is checked for
what it tells the reader to do next and whether the API it names still
exists. The governance map is checked against the catalogue in both
directions, and the shipped catalogue and every one of its 40 scaffolds
are executed. And no sentence in this README or CONTRIBUTING.md runs past 80
words, with the extractor that checks it asserted to have found the
prose - a bound this paragraph itself was 694 words over.

The suite is order-independent: it passes shuffled, which matters because
several of these tests swap a module-level verdict or close a socket and have
to put it back. It asserts that each system answers every outcome its blueprint declares,
and that a subset cannot pass. It also runs each system against a stdout
encoded as cp1252 -
the Windows default, which cannot encode Arabic script at all - so a
Windows-only encoding failure is caught on Linux rather than by CI.

## Layout

```
atlas/
  model.py         # Risk, Decision, AgentMessage, Step, RunResult
  errors.py        # what is raised, and what counts as a refusal
  policy.py        # ordered rules, deny-by-default
  governor.py      # review, approvals, audit
  audit.py         # JSONL + SQLite
  memory.py        # four tiers
  budget.py        # limits and circuit breaker
  tools.py         # registry, risk, governed calls
  trying.py        # atlas try: the eight tools on made-up data
  bus.py           # loop-aware async queues
  agents.py        # BaseAgent, Worker, Supervisor
  planner.py       # static, callable, LLM
  verify.py        # postconditions
  orchestrator.py  # L0 driver
  runtime.py       # Atlas: wiring and public API
  catalog.py       # the 40 catalogued systems, as data
  catalog_data/    # systems.json, generated from agent-atlas
  blueprint.py     # declared outcomes, and the exit code
  console.py       # UTF-8 stdout, so non-ASCII output survives Windows
  healing.py       # checkpoints, recovery plans, a mind over HTTP
  secrets.py       # AST scan for embedded credentials
  redact.py        # credentials taken out of text and JSON
  pii.py           # personal data taken out of a text, and put back
  seal.py          # files that only the holder of a key can read or change
  yaml.py          # YAML, refusing what its two versions read differently
  chat.py          # one request to a model, and a stand-in server
  facts.py         # the numbers and dates in a text, by value
  mcp.py           # a Model Context Protocol server and client
  telemetry.py     # metrics, alerts, traces and logs
  confine.py       # a Python process held to a folder and some addresses
  wasm.py          # a WebAssembly sandbox
  demo.py          # the demonstration system
  cli.py           # atlas demo / catalog / systems / secrets / tools / info / audit
  systems/         # the 25 that run, and their governance coverage
examples/            # shims; the systems themselves live in the package
  quickstart.py      # static plan, no API key
  governed_agent.py  # a real model writes the plan
  hub_of_agents.py   # a catalogued system, running offline
tests/             # 2381 tests
```

## License

MIT - see [LICENSE](LICENSE).
