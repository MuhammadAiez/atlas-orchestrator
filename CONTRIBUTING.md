# Contributing

The most useful thing you can do here is **adopt a catalogued system**.

[agent-atlas](https://github.com/MuhammadAiez/agent-atlas) holds 40 agent
systems and 265 governance rules that were designed and never executed. Four
systems run. Thirty-six do not.

```bash
pip install atlas-governed
atlas catalog --with-tools    # the 20 with named tools: start here
atlas systems                 # the 4 that run, and how much of their governance holds
```

## Adopting a system

Pick one, then:

```bash
atlas catalog <slug>              # agents, tools, governance rules, sources
atlas catalog <slug> --scaffold   # the structure the page determines
```

The scaffold gives you capabilities, workers and a stub per named tool. The
work is everything else. The existing implementations took between 300 and
900 lines on top of a ~110-line scaffold, and almost none of that was wiring.

### Reuse before you write

Before implementing a rule, check whether the library already keeps it. Three
mechanisms came out of implementations and moved into the library because more
than one design asked for them, and the next adopter should not write a fourth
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
  point 5 below. All four implementations had hand-rolled a weaker version.
- `atlas.console` - `banner`, `RULE`, and UTF-8 stdout.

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
   recovery-plan request. A fallback that fires on a denial hands the caller
   a value the governor refused to produce and tells them it worked. This is
   the single easiest way to make an implementation dishonest, and it is
   easy to do by accident: the Urdu Language Algorithms system did it, and
   the symptom was a fault count one higher than the number of faults.

### Registering it

Add a `RunnableSystem` to `atlas/systems/__init__.py` and put the module in
`atlas/systems/`. Add the `## Implementation` section to the catalogue page in
agent-atlas, so both repositories agree; a test asserts they do.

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

## Other contributions

Bug reports with a failing case are welcome. So are corrections to the
catalogue: it was transcribed from conversation archives, and if a page
misreports what a system was designed to do, that is worth fixing at the
source.

What this project will not take is a change that makes a governance claim
bigger than its mechanism.
