# Contributing

The most useful thing you can do here is **adopt a catalogued system**.

[agent-atlas](https://github.com/MuhammadAiez/agent-atlas) holds 40 agent
systems and 265 governance rules that were designed and never executed.
Twenty-one systems run. Nineteen do not.

```bash
pip install atlas-governed
atlas catalog --next          # which of the 19 to take on, ranked
atlas catalog --with-tools    # the 20 with named tools
atlas systems                 # the 21 that run, and how much of their governance holds
```

## Adopting a system

`atlas catalog --next` ranks the nineteen by how much governance they
carry, discounted for tooling that would have to be invented first and for
maturity the catalogue is unsure of. Take the top one for the largest
contribution, or something further down for a smaller first one - the list
is ordered so that choice is yours to make informed. Three of the
nineteen state no governance rules at all, and it says which, because
adopting one of those raises the system count while adjudicating nothing.

Having picked:

```bash
atlas catalog <slug>                  # agents, tools, governance rules, sources
atlas catalog <slug> --scaffold       # the structure the page determines
atlas catalog <slug> --registration   # the registry entry, rules verbatim
```

The scaffold gives you capabilities, workers, a stub per named tool, a
blueprint declaring one outcome per governance rule, and an approver that
**refuses**. Leave that approver refusing until you have a real decision to
put there - a prompt, a ticket, a rule. It used to emit one that returned
`True`, and a HIGH-risk action marked `needs_approval` then ran unattended
while the run reported success.

`--registration` writes the `RunnableSystem` entry for
`atlas/systems/__init__.py` with every governance rule placed verbatim and
every mechanism left empty for you to fill. Use it rather than retyping the
rules: a test compares the registry's rule text against the catalogue in both
directions, and hand-transcription is where a rule quietly becomes a
paraphrase. It deliberately pre-fills no mechanism, because generating one
would be generating a claim nobody implemented.

The work is everything else. The twenty-one existing implementations run from 500
to 2,321 lines on top of a scaffold that is 105 lines for the median
catalogue page, and almost none of that is wiring. For the most recent,
the AI Care Companion, the scaffold was 97 lines: it placed
eight governance rules verbatim, no tool stubs and five capability mappings.
The module came to 918 lines, with 125 more in its tests. What it keeps is
359 more, its ear 244 and its radar 110. `wellcheck` is 625, with
380 for the rhythm of a home, 571 for the watch, 441 for Home Assistant and 181
for what it shows. All eight rules are enforced, and the scaffold could not have
known what they take. "Risk events" needs an idea of what is usual, and the one
that worked in made-up homes called twice as often in real ones, where sensors
see things that are not there. "Revocable" needs a key to destroy.
Deciding what an underspecified rule asks for, and saying so, is part of the
work it leaves to you. The ratio is the honest measure of what
a scaffold does: it transcribes the claim and leaves every mechanism to be
written.
Treat it as a transcription aid and a set of safe defaults, not a labour
saver.

### Reuse before you write

Before implementing a rule, check whether the library already keeps it. These
mechanisms came out of implementations and moved into the library because more
than one design asked for them, and the next adopter should not write another
copy:

- `Worker(max_retries=…, retry_delay=…, retry_backoff=…, retry_max_delay=…,
  fallback=…)` - bounded exponential backoff and a marked fallback value.
  Four catalogued systems specify retry-with-backoff.
- `atlas.healing` - `SelfHealingAgent`, deep-copied `Checkpoint`,
  `GeneralIntelligenceMind` for routing error analysis to a model.
- `atlas.secrets` / `atlas secrets` - an AST scan for embedded credentials.
  **Five** catalogued systems state that rule, which makes it the most
  repeated one in the catalogue.
- `atlas.blueprint` - declared outcomes, and the exit code. Required: see
  point 5 below. The first four implementations had each hand-rolled a
  weaker version.
- `atlas.console` - `banner`, `RULE`, and UTF-8 stdout.
- `atlas.wasm` - a standard-library WebAssembly sandbox: a module is given
  only the host functions it is offered, at the signatures offered, with
  bounds-checked memory and fuel charged per instruction and per host call.
  The Sovereign Agent ships its model through it and the Nexus Play graph
  runs developers' agents in it. The C++ Finance skills compile C++ to it.
- `atlas.confine` - confines a Python process to a workspace, a program folder
  and the addresses it is given, by an audit hook it cannot take off. The
  Digital Housing Enterprise runs each agent in one and the Scalable Economy
  agent runs a model's code in one. Its docstring says what it does not stop.
- `atlas.telemetry` - metrics in Prometheus's text format, alert rules, spans and
  logs sent as OpenTelemetry's OTLP, and a scraper and collector to read them
  back. Its answers are checked against Prometheus's. Four catalogued designs
  name Prometheus and four OpenTelemetry.
- `atlas.yaml` - reads and writes YAML, and refuses the words that YAML 1.1 and
  1.2 read differently, so `enabled: off` is an error and not a string that
  counts as true. **Seven** catalogued designs keep their configuration in it.
- `atlas.pii` - takes personal data out of a text or a table's rows, with a mark
  in its place, and puts it back for the person who asked.
- `atlas.seal` - encrypts data so that only the holder of a key can read or
  change it, and so that one file cannot stand in for another.
- `atlas.redact` - takes credentials out of text and JSON on their way to a log
  or another program. **Five** catalogued designs ask for it.
- `atlas.chat` - one request to a model over OpenAI's API, and a stand-in server
  on loopback whose replies a test makes up.
- `atlas.facts` - the numbers and dates in a text, by value, for checking that a
  rewrite kept them or that a summary invented none.
- `atlas.mcp` - an MCP server and client over stdio. A typed function becomes a
  tool with the schema FastMCP would write, and neither side makes or takes a
  call that was not advertised. **Six** catalogued designs name MCP.

Where your system's rule is the same rule in different words, map it to the
library mechanism and say so in the `Mechanism` text. Where it genuinely
differs, implement it - and if a second system later wants the same thing,
that is the signal to move it here.

### What an implementation has to do

These are not style preferences. They are what made the first ones honest, and
each was learned by getting it wrong first.

1. **Express the architecture, not the original code.** The source
   conversations named C libraries, Redis, NATS, FastAPI, Rego. Atlas has no
   dependencies and adding one is not the trade. Substitute the standard
   library and *say which substitution you made*, in the module docstring and
   in the registry entry.

2. **Declare what you did not implement.** Every absence goes in
   `not_implemented` and in the docstring. The Hub of Agents does not do
   libgit2 commit repair; the Reflex Arc evaluates no Rego. Saying so costs
   nothing and is the difference between a demonstration and a claim.

3. **Map every governance rule, verbatim.** A system's rules come from its
   catalogue page. Copy each one into a `Mechanism`, and either state the
   mechanism that keeps it or leave the mechanism empty. A test checks the
   text against the page in both directions, so you cannot invent a rule you
   enforce or omit one you do not. **Leaving a rule unmet is fine. Hiding it
   is not.**

   A stated mechanism also has to name the code it rests on, in `evidence`:

   ```python
   Mechanism(
       "Only repositories marked approved are stored in the central "
       "approved-repositories SQLite database.",
       "push_record carries needs_approval=True",
       evidence=("push_record", "_call_approver")),
   ```

   `tests/test_mechanisms_run.py` resolves every name against the package
   and then asserts it was entered while your system ran, so a rule cannot
   be reported as enforced by description alone. Until that test existed,
   `implemented` was `bool(self.mechanism)` and the firmest check in the
   suite was that the description exceeded twenty characters — which a
   system enforcing nothing also clears.

   Three kinds of name will not pass, and each cost an attempt to find out:

   - **Data is not evidence.** `AGENT_ROLES` and `Policy.deny_patterns`
     are not callable, so nothing is entered when the governance reads
     them. Name the function that reads them.
   - **A bare class is not evidence.** `KnowledgeStore` has no code of
     its own; `KnowledgeStore.remember` does.
   - **The function your rule blocks is not evidence.** The Reflex Arc's
     deny-list rule was first given `fetch_artifact_at_runtime`, which
     resolves and never runs — the policy refuses it before its body is
     entered. Its *absence* from the trace is the rule being kept, so
     citing it asserts the refusal failed. Name the gate instead.

   If the only names you can offer are ones every run enters — `main`,
   `Blueprint.ok` — the rule is not enforced yet. Leave the mechanism
   empty and say so.

4. **Make the central rule falsifiable, then falsify it.** This is the whole
   exercise. The Reflex Arc claims a Spoke survives the Hub going dark, so the
   implementation *stops the Hub's socket* and runs the Spoke again. Asserting
   that a check ran proves nothing; the first version of the Hub of Agents
   asserted validation had *run* and happily stored a record that failed it.
   Find your system's equivalent and measure it.

5. **Declare expected outcomes up front, with `atlas.blueprint`.** Not a
   convention any more - a type:

   ```python
   def blueprint() -> Blueprint:
       bp = Blueprint("Blueprint outcomes")
       bp.declare("a corrupt payload is refused before the push")
       return bp

   # ... during the run
   bp.hold("a corrupt payload is refused before the push", refused, detail)
   return bp.report()
   ```

   `hold` on an undeclared name raises: a check recorded after its result is
   known is a description, not an expectation. Answering one twice raises.
   And **an outcome declared but never reached fails the run** - this is the
   one that matters, and it is the one the first four implementations got
   wrong. Silencing a scene of Urdu Learning used to print `all 22 blueprint
   checks held` and exit 0, with twenty-nine declared and one whole
   governance rule undemonstrated. `atlas systems <slug> --blueprint` prints
   the promise without running it.

   **Answer each outcome with something the run produced.** An outcome is
   only as good as what its condition reads, and a condition can be decided
   before the program starts. The SPIM hub declared "per-agent bounds are 3
   retries and 30 seconds" and answered it with `AGENT_MAX_RETRIES == 3 and
   AGENT_TIMEOUT_SECONDS == 30.0` - two module constants compared with
   themselves. It held on every run, and it would have held with both values
   passed to nobody, which is what was happening: the retry bound reached
   the workers and the timeout reached nothing. The fix reads the bound back
   off the ten registered workers. `tests/test_outcomes_read_the_run.py`
   parses every `bp.hold` in this package and fails on a condition that
   mentions no name the run computed, so a new system is covered the moment
   it is added.

6. **Mutation-test each mechanism.** Break it on purpose and confirm a test
   fails. If no test notices, the mechanism is decoration. This is also how
   you discover that a guarantee has two sources - worth knowing, and worth
   writing down when it happens.

7. **No new dependencies, and no network beyond loopback.** A contributor on
   a train must be able to run it.

   If your system prints anything outside ASCII, call
   `atlas.console.use_utf8_stdout()` at the top of `main()` and use
   `atlas.console.banner`. Windows defaults stdout to cp1252, which cannot
   encode Arabic script, CJK, or even a box-drawing rule; on Linux you will
   never see it, and the run dies before its first check. There is a test
   that runs every registered system against a cp1252 stdout, so a new one
   is covered the moment it is registered.

8. **A refusal is not a fault.** `PolicyDenied`, `ApprovalRejected` and
   `InvalidArguments` must never reach a retry, a fallback or a
   recovery-plan request. When one of your own tools says no, raise a
   subclass of `atlas.Refusal`, and the worker keeps to the same rule. A fallback that fires on a denial hands the caller
   a value the governor refused to produce and tells them it worked. This is
   the single easiest way to make an implementation dishonest, and it is
   easy to do by accident: the Urdu Language Algorithms system did it, and
   the symptom was a fault count one higher than the number of faults.

### Registering it

Generate the entry with `atlas catalog <slug> --registration`, fill in each
mechanism **and its `evidence`**, and paste it into
`atlas/systems/__init__.py` with the module in `atlas/systems/`. Leave both
empty for any rule you do not keep - that is what `[  NOT   ]` in `atlas
systems <slug>` reports, and it is the honest answer. A rule only half kept
is not kept: the AURGUS control plane reports two of its twelve unmet, one
because the rule asks for token accounting that does not exist and one
because it bundles eight guardrails of which four are absent.

Filling in only the mechanism leaves the rule unmet, by design — see point 3
above for what `evidence` has to name. The generator says so in the comment
it prints, and `tests/test_scaffold.py` reads the fields `implemented`
consults and fails if the generated entry stops mentioning one of them, so
this instruction cannot drift from the definition again. It did once: the
stage that made evidence mandatory left this generator offering a single
slot, and a contributor who filled it in exactly as told got a system whose
every rule reported unmet.

Add the `## Implementation` section to the catalogue page in agent-atlas and
regenerate the snapshot with `scripts/build_catalog_data.py --source
../agent-atlas`, so both repositories agree; a test asserts they do. Name
your declared absences specifically enough to be checkable - a test requires
each one's longest word to appear in the module docstring, so "the rest" will
not do.

There used to be a coverage tripwire here to warn you about: a test that
failed once enforcement crossed a set share of the catalogue, so the headline
figure could not creep up without someone looking. It was raised twice and
crossed a third time by the seventh system, and it is gone. It was a fraction
defending a fraction - the sentence it protected put the unenforced share at
80%, and expired in the same commit as the threshold did - and the job it was
doing is now done better by the
figure-equality tests, which fail with the stale sentence in the message
rather than with an instruction to go and look. Adopting the seventh system
failed seventeen of them.

So there is no constant to raise, and the figures you will have to restate
are named by the failures themselves: the pasted `atlas systems` output in
the README, the prose under it, `atlas.systems`' own docstring, the counts in
this file, and the table and headline in agent-atlas. For nine stages the
claim was a word rather than a number: that the larger part was not enforced.
It stopped being true at 133 of the 265 rules, and the seventeenth system
passed that. Most of the catalogued governance is enforced now, by a margin of
seventy-one rules. `tests/test_fraction_claims.py` checks that word and the
fraction words in the prose against the real share, so each has to be true,
or hedged in the right direction. 168 of 265 are enforced today, which is
over a half.

### Naming agents

Do not name a worker or supervisor `orchestrator`. The runtime's own
orchestrator answers to that name on the message bus, and a second holder
took its replies: the step reported success with its output silently dropped,
and a run with more workers timed out waiting for itself. `Atlas.worker`
refuses the name now, and the scaffold generator renames it to
`orchestrator_role` with the capability left as `orchestrator`. The same
refusal covers any two agents sharing one name.

## Running the checks

```bash
python -m unittest discover -s tests -t . -v
```

No test dependencies. The suite runs on 3.10 through 3.13 and must pass under
`-W error::ResourceWarning` - leaking a sqlite handle or a socket is a bug,
not a warning. It must also pass in a shuffled order: several tests swap a
module-level verdict or close a socket, and a test that leaves one swapped
makes a later test pass for the wrong reason.

```bash
python -W error::ResourceWarning -m unittest discover -s tests -q
```

## Cutting a release

The version in `atlas/_version.py` must never be one that
[CHANGELOG.md](CHANGELOG.md) records as released. `tests/test_release_claims.py`
enforces that, and `scripts/check_published.py --install` checks the same
claim against PyPI itself. This rule exists because it was broken twice:
`0.3.0` was bumped and never published, and `0.6.0` was published and then
had two stages merged on top of it without a bump, so the README advertised
seven running systems under a `pip install` that gave you six.

So one commit does the whole job, and the suite fails if it does half:

1. Move the `## Unreleased - will be X.Y.Z` heading to `## X.Y.Z - <date>`,
   leaving its figures as they are. They were already checked against the
   code by `tests/test_release_claims.py`.
2. Open a fresh `## Unreleased - will be <next>` section above it, with the
   same figures, since nothing has changed yet.
3. Set `atlas/_version.py` to `<next>`, and `pyproject.toml` with it.
4. Update the README's "The latest published release is **X.Y.Z**" sentence.
   A test holds it to the changelog's newest release.
5. Run `python scripts/check_published.py` - it should report that `X.Y.Z`
   is not yet on PyPI, which is the state you want on the way in.

Publishing itself is two steps nobody can do from a session: creating the
GitHub release, which is what fires `.github/workflows/publish.yml` through
Trusted Publishing, and approving the `pypi` deployment environment. A git
tag alone does not publish.

Once it is out, run `python scripts/check_published.py --install --all`.
It installs every released version into a throwaway virtualenv in turn and
asks each what it runs, and the answers have to be the figures the changelog
records. That is the only check in the project that compares the record with
the artifact rather than with the repository.

CI runs the same script with `--install` alone, which checks the newest
release only. The difference matters and was measured, not guessed: breaking
the newest release's figures is missed by the offline suite and caught by
the script, while breaking an *older* release's figures is caught offline -
by the test that coverage never goes backwards - and missed by the script
unless `--all` is passed. The monotonic chain is the weaker of the two,
because it cannot see a wrong figure that happens to preserve the order. So
`--all` belongs at release time, where the extra minute is free, rather than
on every push.

## Other contributions

Bug reports with a failing case are welcome. So are corrections to the
catalogue: it was transcribed from conversation archives, and if a page
misreports what a system was designed to do, that is worth fixing at the
source.

What this project will not take is a change that makes a governance claim
bigger than its mechanism.
