# What Atlas is, what it is worth, and what finished means

This document is the project's verdict on itself and the definition of done
it is working against. Its figures are checked by the test suite, for the
same reason every other figure here is: a roadmap that drifts from the code
is the defect this project keeps catching.

---

## 1. The verdict

**What exists.** A catalogue of 240 named agents across 40 agent systems and
265 governance rules, transcribed from about two years of weekly design
conversations. An orchestrator that runs 25 of those 40 systems and enforces
193 of the 265 rules. 2386 tests on the orchestrator, and a separate
consistency checker on the catalogue repository.

**What is unusual about it.** Not the orchestration. Agent frameworks are
abundant, and Atlas is not the most capable one. The unusual property is
that Atlas cannot overstate its own governance coverage.

A rule counts as enforced only when four things hold at once. The rule is
quoted verbatim from the catalogue. A named mechanism implements it. That
mechanism cites the callables it rests on. A profiler confirms those
callables were entered while that system ran. There are 636 such citations,
and a test re-measures all of them on every run.

That last condition is the one that is hard to fake. Code can exist and
never run; a citation can name a dataclass field, a bare class, or the very
function a rule blocks. Each of those reads as enforcement and proves
nothing. All three are rejected by name.

**What it is not.** It is not a product anyone depends on yet. 15 of the 40
catalogued systems do not run. 61 of the 265 rules are not enforced,
because the systems holding them have no implementation. Ten more are
declared unmet by the systems that do run, each with a stated reason. No
external user has been observed using it.

**What it is worth.** The honest claim is narrow and defensible: this is a
governance layer whose coverage figure cannot be inflated, with 193 rules
under that standard and a documented path for adding more. It is not a
governed orchestrator for 40 systems. It is two fifths of that by systems
and half by rules, built to a standard the rest will have to meet.

The broader claim worth making is methodological. Forty-one development
stages, each of which found the previous stage's self-deception. A headline
that counted whatever ran. Two constants compared against each other.
Outcomes decided before the run. A README checked against itself. Rules
satisfied by absence. A coverage figure resting on prose. An onboarding
generator exempt from the definition it taught. A document checked for truth
but never for readability. A release check nobody ran. A condition that
could never hold. A ranking that counted rules no code can keep. A ranking test that held
only while the right pages were left. Counts spelled from tables that ended
at the last number seen. A package import that
put every system's code inside each system's audit. A sandbox that ran a
module no real engine would accept. An evidence check that could not see into
another process. A fact check that read "two hundred" as two. A
compiler that zeroed the wrong number of elements while every outcome held.
A policy that was assigned and never read. A
list of the package's own files that no test had read for twenty stages.
Planted faults counted as caught by a test that failed without them.
Odds that were checked on one project over and over, where the promise is
about many. A web page that promised more than the guide behind it. A
measurement on thirty homes that left out two, and said nothing.
Odds of 85% that came true in 84 of 100 cases, in a check that forgave it.
A detector of false adverts that seemed twice as good while copies of one advert
stood on both sides of the trial. Sentences kept aside for a trial, and printed
before it. A leader who was elected on the strength of an old message. A demonstration
that promised to stay in one folder, and looked through the whole disk. A table of
what other programs can do, in which the first look at the packages themselves found
two tools that were not there. Three pages
that had been tried in one browser, and did nothing in another. Every
one was found by measurement rather than by review, and that record is the
asset.

---

## 2. The goal, as five conditions

The stated goal is a systematic platform with a library, where all the
systems run in one place, and which the community can use. These are the
five conditions that satisfy it. Each is phrased so a script can decide it.

**C1 — Every catalogued system runs.** The set of runnable systems equals
the set of catalogued systems. *Now: 25 of 40.*

**C2 — Every rule is adjudicated.** Each rule in each catalogued system is
either enforced to the standard in section 1, or explicitly declared unmet
with a stated reason. No rule is silent. *Now: 204 of 265 adjudicated, being
193 enforced and 11 declared unmet.*

**C3 — One install reaches all of it.** The newest published release runs
every system the repository runs and enforces every rule it enforces. The
version numbers cannot match, because the repository has to move one ahead
the moment a version is published; what must match is what they run. *Now:
holds. The newest published version is 0.27.0, which runs 25 systems and
enforces 193 rules, as the repository at 0.28.0 does.*

**C4 — A stranger can add a system without help.** The documented path is
generated by the tool, held to the definition it generates for, and says
which system to pick. *Now: holds. `atlas catalog --next` ranks the 19.*

**C5 — No claim about the project goes unchecked.** Every figure stated in
any document is derived from the code and verified, including the figures in
this file. *Now: holds, and must keep holding as C1 and C2 land.*

Two conditions have a measurable gap, and three hold. C3 reopens with every
adoption, and closes again only when a release ships it.

---

## 3. What remains, measured

**15 systems, 61 rules.** Three of the 15 state no governance rules at all:
`aurora-x1-command-os`, `cli-hub-for-agents` and `number-of-running-agents`.
These need rules written, or need marking as rule-free by design. Adopting
them as they stand would raise the system count while adjudicating nothing.
Of the 12 that do carry rules, 9 name no tools, covering 44 rules.

**Selection.** `atlas catalog --next` ranks the candidates by rules carried,
discounted for tooling that has to be invented and for maturity the
catalogue is unsure of. The naive alternative, ranking by mean rules per
page, has three times crowned a near-empty page. One honest note on the
metric: a term meant to favour systems reusing tools already built
contributes almost nothing, because tool names across these 40 systems
barely overlap. The current
first pick is `agi-architecture-for-biological-instrument-departments`,
carrying 6 rules.

A second note, learned by adopting the previous first pick. The metric counts
rules, and `financial-system-stack-agi` led with 13. Four of those needed a
proof assistant, a WebAssembly runtime, a cipher suite or an auditor, and
were declared unmet. A rule no code can keep still counts toward C2 once it
is declared, but it adds nothing to what runs. The ranking cannot see that
difference, because it is in the wording of the rules and not in their
number.

A third note, from the adoption after that. Its first pick,
`dockerized-rag-records-agent`, carried five rules, fewer than the median
candidate's six. The metric discounts a page for medium confidence, partial
maturity or naming no tools, and Stage 21 took the last fully specified page
with eight rules. A test had asserted that the first pick always carries
more rules than the median, which the formula never promised. It now
asserts what the formula does promise: more rules never rank lower when
everything else is equal.

**Pace.** 25 systems arrived over 24 adoption stages, which is 1.04 systems
per adoption stage. Those 24 adoptions fell within 41 stages, which is 0.59
adoptions per stage. On those two rates the remaining 15 systems need about
14 more adoption stages, and therefore about 24 more stages in total. The
projection rose by ten stages after it was first written, because stages 16
to 19 adopted nothing: they repaired the instruments. Each adoption since
has brought it back down. This
is an extrapolation from this project's own history rather than an estimate
of effort, and it assumes the standard in section 1 is never relaxed.

---

## 4. Staging

Each stage closes the same way: a mutation run that breaks the stage's own
checks and confirms they fail, including mutants that leave every claim in
place while disabling the instrument behind it.

- **Done — C4.** The selection metric is in the tool, so "which system
  should I add?" has an answer there rather than in my reasoning.
- **Done — C3.** 0.27.0 is published, and installing it reports what the
  repository runs. Each adoption reopens it, and closing it again needs the
  maintainer, because cloud sessions cannot publish releases.
- **Next — C1 and C2, repeatedly.** Adopt systems in ranked order. Write
  rules for the three that have none, or mark them rule-free.
- **Throughout — C5.** Every figure added stays checked, this file included.
