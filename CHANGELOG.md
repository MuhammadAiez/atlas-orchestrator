# Changelog

This file exists because the version string had come loose from the world
three separate times, and each time something inside the repository agreed
with something else inside the repository, so nothing noticed.

1. The planner's HTTP `User-Agent` said `0.1.0` while the package said
   `0.2.0`. Fixed by moving the version into one leaf module, `atlas/_version.py`.
2. `0.3.0` was written into `pyproject.toml`, carried through two commits,
   and never tagged or published. `0.4.0` went out next. There is no
   `0.3.0` of this package and there never was.
3. `0.6.0` was published with six running systems. Two more stages then
   merged into `main` without a version bump, so `main` claimed to be
   `0.6.0` while running seven systems and enforcing eight more governance
   rules than the `0.6.0` anyone could install.

The third is the one worth dwelling on, because the README advertises
`pip install atlas-governed` immediately above a pasted `atlas systems`
listing, and every figure in that listing is read back and checked by
`tests/test_readme_figures.py` — against the working tree. So the checking
machinery is what made the claim false: it held the README to code that was
ahead of the published package, and no test knew the difference.

What this file is for, then: it is the record of what each released version
actually contained, so that a claim about `pip install` has something to be
checked against. The figures below were measured by installing each version
from PyPI into a clean virtualenv and running `atlas systems`, not
reconstructed from notes. `tests/test_release_claims.py` reads them back,
and `scripts/check_published.py` checks them against PyPI itself.

The one rule this file imposes: **the version in `atlas/_version.py` must
never be a version this file records as released.** A stage that merges
without a bump fails the suite.

## Unreleased — will be 0.28.0

- systems running: 25 of 40
- governance rules enforced: 193 of 265

Stage 41 (this change) — No new system. The three browser pages did not work in
Firefox, since 0.26.0 for two of them: none of the programs started. Firefox holds a
module that another one brings along for a worker of its own, which the pages' rule
forbids. `docs/site/worker.js` asks for it by itself now, and the rule is as strict as
it was. All three pages were tried in Firefox 162 and in WebKitGTK 2.52, whose engine
is Safari's. `tests/test_in_firefox.py` opens them in a real Firefox where there is one.
Each answer ends with "Was this right?". The link fills in a form on GitHub with the
page's name, its version and its headline, and with nothing that was pasted. Without an
account there, somebody can copy the same as a short report.
2386 tests.

After 0.27.0 (`f045fc8`) — 0.27.0 is published, uploaded on 2027-01-01,
and installing it from PyPI reports 25 systems and 193 rules, as 0.26.0 did.
`scripts/check_published.py --install --all` asked every published artefact itself
before this entry was written. The tree moves to 0.28.0, and C3 holds. The page about
AI apps was tried at its public address, and answers there.
2381 tests.

## 0.27.0 — 2027-01-01

- systems running: 25 of 40
- governance rules enforced: 193 of 265

Stage 40 (`abbef0f`, merged in `9210405`) — No new system. AgentGate says what the servers of one app
can do together: one reads what is yours, one reads what others wrote, and one can
send something out. Where the three meet, one web page or one mail is enough to give
your things away, and it says by which servers, and how to close the way.
`agentgate` and `agentgate scan` say it for the apps on your computer. The third page
that runs in the browser, `docs/what-can-my-ai-do.html`, says it for settings that
somebody pastes, in the forms of Claude, Cursor, VS Code and Codex, or as the line
from some instructions. No value of a setting is in its answer.
It knows 65 common servers, by reading their packages and not by running them.
`scripts/read_servers.py` looks every tool named in the table up again in what npm and
PyPI publish today.
The scanner no longer warns about the `cmd /c` that Windows needs before `npx`, and it
finds a credential in an address.
2381 tests.

After 0.26.0 (`996dd2b`) — 0.26.0 is published, uploaded on 2027-01-01,
and installing it from PyPI reports 25 systems and 193 rules, the figures
Stage 38 merged and Stage 39 left as they were. `scripts/check_published.py
--install --all` asked every published artefact itself before this entry was
written. The tree moves to 0.27.0, and C3 holds. Both browser pages were tried at
their public address, and answer there.
2359 tests.

## 0.26.0 — 2027-01-01

- systems running: 25 of 40
- governance rules enforced: 193 of 265

Stage 39 (`2736885` to `14a5636`, merged in `936a686`) — No new system. Two of the tools now run in the browser,
with nothing to install: `docs/is-this-job-real.html` and `docs/was-it-luck.html`.
The website brings Python itself along (Pyodide, 13 MB, in `docs/python`) and runs
this project's own modules, so the answers are those of the installed programs. A
test compares them in node. The page's rule forbids it to talk to any other
computer, and that was tried from within.
`atlas` alone now says what there is, and `atlas try` shows all eight tools at work
on made-up data.
The demonstrations of all systems run several at a time in the tests. That part
took five minutes here, and takes a little over one.
Building it found that a sample for AgentGate, which was to read one made-up
folder, looked through the whole disk.
2359 tests.

After 0.25.0 (`7aff3d1`) — 0.25.0 is published, uploaded on 2026-12-31,
and installing it from PyPI reports 25 systems and 193 rules, the figures
Stage 38 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.26.0, and C3 holds.
A test of the care companion failed once on GitHub, and it was the test that was
wrong. It wrote an "x" over the last byte of a sealed file of consents, to see that
such a file grants nothing. Once in 256 times there is an "x" already, and nothing
was changed. It changes each byte now.
2337 tests.

## 0.25.0 — 2026-12-31

- systems running: 25 of 40
- governance rules enforced: 193 of 265

Stage 38 (`3aab4a9` to `73a488f`, merged in `ed61ef2`) — Multi-Agent Financial Trading System runs, the
twenty-fifth system, with all six of its rules enforced. Four agents trade on
made-up markets with made-up money. The part for everybody is a program of its
own: `luckcheck` tests a trading idea on old prices, against simply holding and
against trades that know nothing. [docs/luckcheck.md](docs/luckcheck.md) is its
guide, and the website has a page for it.
On 114 shares with their days shuffled, it called 3.9% of the trials more than
luck, where up to 5% are to be expected. The best of 16 averages fooled it in 1.8%
of them, and fools who keeps quiet about the other 15 in 15.8%. Ten famous rules
on the real prices were ahead of holding in 7.5%.
`scripts/measure_luckcheck.py` does it again.
Building it found that an agent that had fallen silent was elected again, since an
old message of its own still counted, and that two agents then believed that they
led. The demonstration had also not shown that an order is filled at the next
price: a fault that was planted there went unnoticed.
One slow Mac on GitHub needed 44 of the 45 minutes that a test run may take, so a
run may take 75.
2337 tests. C3 reopened as designed: 0.24.0 runs twenty-four systems, and
the tree runs twenty-five until 0.25.0 ships it.

After 0.24.0 (`1e0cd40`) — 0.24.0 is published, uploaded on 2026-12-31,
and installing it from PyPI reports 24 systems and 187 rules, the figures
Stage 37 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.25.0, and C3 holds.
2282 tests.

## 0.24.0 — 2026-12-31

- systems running: 24 of 40
- governance rules enforced: 187 of 265

Stage 37 (`5be03e7` to `bc721bc`, merged in `b11c07a`) — Phone Orchestra Under Laptop Command runs, the
twenty-fourth system, with all five of its rules enforced. The part for everybody
is a program of its own: `orchestra` shows a code, and each phone that scans it
helps from its browser. They make photos smaller, run a function over a list and
say a sentence. [docs/orchestra.md](docs/orchestra.md) is its guide, and the
website has a page for it.
Four real browsers of unequal speed made 40 photos smaller in 2.5 seconds, and in
6.8 taking turns. Of 40 sentences that had no part in making it, it understood 22
alone, and 33 with a small model held to a grammar. `scripts/measure_orchestra.py`
does it again. No real old phone was at hand.
Building it found that a grammar makes a model's answer well formed and no truer:
a model of half a billion parameters turned the weather into a reminder. So what
a model understood is always said back. A "stop" that came a moment after the
work had ended took a reminder to take pills with it. Now that takes two.
2282 tests. C3 reopened as designed: 0.23.0 runs twenty-three systems, and
the tree runs twenty-four until 0.24.0 ships it.

After 0.23.0 (`f171826` and `ea73ffb`) — 0.23.0 is published, uploaded on 2026-12-30,
and installing it from PyPI reports 23 systems and 182 rules, the figures
Stage 36 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.24.0, and C3 holds.
A test run on Windows had ended in the middle of a test, without a word. SQLite
ends the whole program if a database is closed while another thread writes to it,
and four systems closed theirs without waiting. They wait now. A test looks at
every database that threads share, and the runs on GitHub say where a crash was.
2209 tests.

## 0.23.0 — 2026-12-30

- systems running: 23 of 40
- governance rules enforced: 182 of 265

Stage 36 (`0b919f2` to `fe0a1a3`, merged in `c0a95ee`) — Reddit Remote Skills runs, the twenty-third system,
with all eight of its rules enforced. The part that judges a post is a program
of its own: `jobcheck` reads a job post or a recruiter's message from any site,
says what is wrong with it in its own words, what it leaves out and what to ask,
and finds what a page hides from the eye. Reddit lets no program in without its
approval, so people save the posts themselves.
[docs/jobcheck.md](docs/jobcheck.md) is its guide, and the website has a page for
it.
Of 125 real scam messages that had no part in making it, it finds signs in 62%,
and of 170 fake adverts on a job site in 7%. `scripts/measure_jobcheck.py` does
it again. It also shows why others report more: a program that learns finds 79%
of the fakes while copies stand on both sides, and 34% when they do not.
Building it found that fifty thousand digits in a row kept a search busy for
ever, and that `{0,12}` in a formatted string is no longer a count, so that two
signs had stopped working without a word.
2207 tests. C3 reopened as designed: 0.22.0 runs twenty-two systems, and
the tree runs twenty-three until 0.23.0 ships it.

After 0.22.0 (`d9774c4`) — 0.22.0 is published, uploaded on 2026-12-29,
and installing it from PyPI reports 22 systems and 174 rules, the figures
Stage 35 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.23.0, and C3 holds.
Trying the installed `recollect` showed that it said "Broken pipe" after
`| head`. So did the other four tools of the website, where `atlas` itself had
learned to keep quiet long ago. One function in `atlas/console.py` now does it
for all six. 2151 tests.

## 0.22.0 — 2026-12-29

- systems running: 22 of 40
- governance rules enforced: 174 of 265

Stage 35 (`ef8aa69` to `2979262`, merged in `0c23860`) — The Personal Memory Exocortex runs, the twenty-second
system, with all six of its rules enforced. Its personal half is a program of
its own: `recollect` reads the files in which ChatGPT, Claude and DeepSeek give
people their own chats, keeps them on that person's computer, and finds things
in them, for the person and for the AI apps that they use now. Text ends after
90 days unless it is marked to stay, passwords and keys are left out, and an app
can suggest what to keep but not keep it.
[docs/recollect.md](docs/recollect.md) is its guide, and the website has a page
for it.
On 293 questions of the public test LongMemEval that had no part in making it, a
chat with the answer was among the first five in 98%.
`scripts/measure_recollect.py` does it again.
Building it found that odds from a price's own past said 94% and came true in
84%, so that the confidence which has to exceed 85% is now what earlier odds of
that size were worth; and that two notes of the same moment replaced each other.
2150 tests. C3 reopened as designed: 0.21.0 runs twenty-one systems, and
the tree runs twenty-two until 0.22.0 ships it.

After 0.21.0 (`ed806b6` to `03146fa`) — 0.21.0 is published, uploaded on 2026-12-29,
and installing it from PyPI reports 21 systems and 168 rules, the figures
Stage 34 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.22.0, and C3 holds.
Two runs of the tests on `main` had each failed once. Every server here let five
callers wait, which is Python's default, and the 27 processes of the housing
system call at the same moment: whoever found no place gave up after twenty
seconds. All of them now have room for 64, and a test looks at each. On macOS,
code that was stopped for its memory was reported as too slow if the system took
its time to end it. 2070 tests.

## 0.21.0 — 2026-12-29

- systems running: 21 of 40
- governance rules enforced: 168 of 265

Stage 34 (`6b261d6` to `36b3610`, merged in `253d933`) — The AI Care Companion runs, the twenty-first system,
with all eight of its rules enforced. The watch over the home is a program of
its own: `wellcheck` learns from the motion sensors in Home Assistant how long
it is usually quiet at each time of day, asks the person when it is quiet for
longer, and calls the family until somebody answers. It says before anybody
relies on it how often it would have called for nothing and how soon it would
have noticed. [docs/wellcheck.md](docs/wellcheck.md) is its guide, and the
website has a page for it.
The rule was chosen on the records of five homes and tried on 24 others, 8,750
days: in the middle one, a stop by day was noticed within two and a quarter
hours half of the time, where one limit for the whole day took four, with one or
two calls a month for nothing. `scripts/measure_care.py` does it again.
Building it found that motion sensors see things in empty homes, so that one
sign neither brings somebody back nor ends a call; that a measurement which lost
two homes said nothing of it; and that "how much" was answered with how.
2067 tests. C3 reopened as designed: 0.20.0 runs twenty systems, and the
tree runs twenty-one until 0.21.0 ships it.

Stage 33 (`47283ab`) — A website, at
<https://muhammadaiez.github.io/atlas-orchestrator/>. It adopts no system.
`scripts/build_site.py` asks AgentGate, sqlguard and critpath, and writes what
they answer into the pages: requests that a visitor hands in and sees stamped,
a table beside what an AI is given of it, and odds that move with a date. The
three guides are pages of it. It loads nothing from anywhere else, works without
scripts, and `tests/test_site.py` fails when a page is no longer what the
programs say. 1954 tests.

After 0.20.0 (`0d73e0c`) — 0.20.0 is published, uploaded on 2026-12-26,
and installing it from PyPI reports 20 systems and 160 rules, the figures
Stage 32 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.21.0, and C3 holds.

## 0.20.0 — 2026-12-26

- systems running: 20 of 40
- governance rules enforced: 160 of 265

Stage 32 (`8c32261` to `844a936`, merged in `30319bd`) — Project Nexus runs, the twentieth system, with six of
its seven rules enforced. The seventh claims GDPR and SOC 2 compliance, which no
program decides, and is declared unmet. Its scheduler is a program of its own:
`critpath` reads a plan from Microsoft Project or Primavera P6, plays it out
thousands of times with how long finished tasks really took, and says how likely
each date is and what decides it. It suggests another order for the crews, or a
second one, and shows only what wins against earlier projects.
[docs/critpath.md](docs/critpath.md) is its guide.
`atlas.seal` joined the library, with ChaCha20-Poly1305 as RFC 8439 has it.
The dates were compared with MPXJ's on 62 plans, the encryption with the
`cryptography` package, and the sign-in with Node's certified `oidc-provider`.
Building it found that a forecast which learns from one earlier project was too
hopeful, as each trade had too few finished tasks to be told from the others.
1943 tests. C3 reopened as designed: 0.19.0 runs nineteen systems, and the
tree runs twenty until 0.20.0 ships it.

After 0.19.0 (`1d3ba78`) — 0.19.0 is published, uploaded on 2026-12-26,
and installing it from PyPI reports 19 systems and 154 rules, the figures
Stage 31 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.20.0, and C3 holds.

## 0.19.0 — 2026-12-26

- systems running: 19 of 40
- governance rules enforced: 154 of 265

Stage 31 (`2e11562` to `b219d8a`, merged in `82d5cf8`) — Agent Engineering Concepts runs, the nineteenth
system, with all ten of its rules enforced. It was not the first pick of
`atlas catalog --next`, which counts rules and not use. Its SQL skill is a
program of its own: `sqlguard` answers an AI app's questions to a SQLite or
PostgreSQL database, and runs nothing that changes data or goes through more
than 100,000 rows. It needed a PostgreSQL client, which is written here because
this package has no dependencies, and which logs in with SCRAM and over TLS.
[docs/sqlguard.md](docs/sqlguard.md) is its guide.
`atlas.pii` joined the library. A model is given `[EMAIL_1]` in place of an
address, can ask about it, and never learns whose it is.
It was used inside Claude Code, behind AgentGate, with PostgreSQL 16. Building
it found that one `SET` switches off PostgreSQL's read-only setting, that SQLite
plans `max(n)` as a search when it reads the whole table, and that a "no" to a
request for approval was not written down, so that a "yes" could follow it.
1849 tests. C3 reopened as designed: 0.18.0 runs eighteen systems, and
the tree runs nineteen until 0.19.0 ships it.

After 0.18.0 (`d42fef5` and `1ebbdbc`, merged in `021a4f3`) — 0.18.0 is
published, uploaded on 2026-12-25, and installing it from PyPI reports 18
systems and 144 rules, as 0.17.0 did: Stage 30 adopted no system. `scripts/check_published.py --install --all` asked
every published artefact itself before this entry was written. The five GitHub
Actions that the workflows use move to their newest versions, as Dependabot
proposed. The tree moves to 0.19.0, and C3 holds.

## 0.18.0 — 2026-12-25

- systems running: 18 of 40
- governance rules enforced: 144 of 265

Stage 30 (`42289a2` to `f4ca3bb`, merged in `157a32e`) — AgentGate for somebody who has just heard of it. No
system was adopted. `agentgate` is a command now. With nothing after it, it
says what your apps start and what is risky about that. `agentgate on` asks
each server for its tools, writes a policy from one of three profiles, and puts
the gate in front of those that work through it. `agentgate off` gives each app
its file back, to the character. `tools`, `blocked`, `allow`, `block`, `log`
and `reset` are the rest of what most people need, and
[docs/agentgate.md](docs/agentgate.md) goes through it with pictures that a
test draws again.
A running gate takes in a change to its policy at once, and tells the app that
the tools may have changed. A policy with a mistake in it blocks everything.
It was run inside Claude Code for the first time, which called tools through it
at the word of a scripted stand-in for the model. That found two things wrong
in 0.17.0. The scanner did not look where Claude Code puts a server unless told
otherwise, which is under each project, nor where Claude Desktop from the
Windows store keeps its file. And a rule that denies a path could be passed on
macOS by writing the path in capitals.
The tests run on Intel Macs. GitHub is short of the others and cancelled many
jobs before they started, so runs were red though no test had failed.
Two older systems answered a request to an unknown address before they had read
it, and Windows then sometimes lost the answer. All servers here read first.
1752 tests.

After 0.17.0 (`5f9786b`) — 0.17.0 is published, uploaded on 2026-12-24,
and installing it from PyPI reports 18 systems and 144 rules, the figures
Stage 29 merged. It is the first release with an SBOM and signed checksums,
and the files on PyPI match them. `scripts/check_published.py --install --all`
asked every published artefact itself before this entry was written. The tree
moves to 0.18.0, and C3 holds until the next adoption reopens it.

## 0.17.0 — 2026-12-24

- systems running: 18 of 40
- governance rules enforced: 144 of 265

Stage 29 (`e6671fa` and `a5f751a`, merged in `59d8b57`) — AgentGate runs, the eighteenth system, with all ten
of its rules enforced. It is a firewall between an AI app and its MCP servers.
`scan` finds the servers that Claude Desktop, Cursor and VS Code would start
and says what is risky about them. `proxy` stands in front of one, passes on
only the calls that a YAML policy allows, and writes each decision to a
hash-chained log first. `test` runs a policy's golden cases, and `report` and
`verify` read the log. The page names no agents, so none is counted.
It was run between the official MCP SDK's client and the official filesystem
and everything servers. That found a rule nobody had written down: the
filesystem server reads a relative path from its own first folder, so the gate
had judged one file while the server opened another. A relative path is now
refused unless the policy says what it is relative to.
This project's own releases have to pass its supply-chain check. Every action
and build tool is pinned, Dependabot watches the pins, and a release carries an
SBOM and signed checksums. The tests run on macOS as well.
The first run there found that macOS refuses the memory limit the Scalable
Economy agent's sandbox sets, and Windows never had one. The process that
starts the sandbox now watches its memory on every system.
`atlas.redact` joined the library, because five designs ask for it. A run of
letters once took it time in proportion to the square of its length, so that a
server could have stopped the gate with one message. A test noticed by being
slow. All of its patterns take time in proportion to the text now.
The list of files in the README said five systems and 543 tests for twenty
stages, and is now read back like the rest.
1700 tests. C3 reopened as designed: 0.16.0 runs seventeen systems, and
the tree runs eighteen until 0.17.0 ships it.

After 0.16.0 (`e9ce03b`) — 0.16.0 is published, uploaded on 2026-12-23,
and installing it from PyPI reports 17 systems and 134 rules, the figures
Stage 28 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.17.0, and C3 holds until the next adoption reopens it.

## 0.16.0 — 2026-12-23

- systems running: 17 of 40
- governance rules enforced: 134 of 265

Stage 28 (`af1c1f7`, merged in `55e1f64`) — the Nexus Personal Automation System runs, the
seventeenth, with all eight of its rules enforced. That is more than half of
the catalogue's rules for the first time. Its agent reads an inbox over IMAP,
summarizes what matters, files newsletters and hands the rest to its person.
What it would do is written to `outputs/`, and a person confirms that exact
text. Every step can be undone, and undoing them all leaves the mailbox and
the files as they were. The agent's connection can send only commands that
change nothing, and a conversation with a sensitive contact is never fetched.
The run's model obeys a message that tells it to leak a mail and delete the
evidence, and gets neither. The same module works on a real inbox, with
`init`, `curate`, `show`, `confirm` and `undo`. It was run against Dovecot,
and not against Gmail or a real model.
Three modules joined the library. `atlas.yaml` reads what YAML 1.1 and 1.2
agree on and refuses the rest, because `enabled: off` is text to one of them
and text counts as true. It accepted 13,700 of 60,000 random documents, and
gave no value that PyYAML or ruamel.yaml read differently. `atlas.chat` and `atlas.facts`
are the Scalable Economy agent's model client and fact check, moved because a
second system needed them.
**Fixed: a policy assigned to a runtime was never read.** `atlas.policy =
stricter` changed what the object said while the governor kept the old policy,
so an action the new one denied still ran. It takes effect now. Assigning
`budget` or `workspace` had the same silent fault and is refused.
Dovecot answers OK to a change on a mailbox opened read-only, which is why the
agent's limits are kept on its own side of the connection.
1619 tests. C3 reopened as designed: 0.15.0 runs sixteen systems, and the
tree runs seventeen until 0.16.0 ships it.

After 0.15.0 (`a599ea1`) — 0.15.0 is published, uploaded on 2026-12-23,
and installing it from PyPI reports 16 systems and 126 rules, the figures
Stage 27 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.16.0, and C3 holds until the next adoption reopens it.

A tool can say no (`eb7e78f`) — `atlas.Refusal` is a base class for a tool's
own refusals. A worker retried any exception a tool raised, so a gate that
refused was asked again, and in Stage 20 the second attempt failed on what the
first had consumed and hid the refusal. A `Refusal` is attempted once, never
reaches a fallback, is audited as `refused` and is reported under its own name.
`PolicyDenied`, `ApprovalRejected` and `InvalidArguments` are now three of
them. One raised inside a tool used to be wrapped as `ToolFailed` and retried,
and no longer is. A worker's error reply carries `refused: True` for all of
them, which the Urdu Language Algorithms' Superintendent reads.
1547 tests.

## 0.15.0 — 2026-12-23

- systems running: 16 of 40
- governance rules enforced: 126 of 265

Stage 27 (`733468c`, merged in `ec92b23`) — the C++ Finance AI Skills run, the sixteenth system,
with all eight of their rules enforced. One agent modernizes a legacy C++
pricing library from its syntax tree and two draft changes to it. Every change
must build, pass its unit tests, return the last version's values, obey six
laws of option prices, keep the exported symbols and be measured before anyone
approves it. The finished library prices an American put with 48% fewer
instructions. A feed parser is fuzzed, which finds a read past the end of a
line and an overflow. A portfolio policy is trained on Sharpe less a drawdown
penalty, an execution agent has to beat VWAP by more than chance, and a
service is deployed only if it can be watched. The pair programmers' drafts
are scripted and the markets are made up. Of the 150 skills the page counts,
eight run.
The package cannot assume a C++ compiler, so it now holds one, for a subset of
C++20 that targets `atlas.wasm`. It agrees with `clang++` and `g++` about 66 of
68 programs and is stricter about the other two, and 3,000 results of random
functions were the same to the last bit. libFuzzer finds the same two faults
in the parser. `--native` builds the results with the compiler on the machine.
`atlas.telemetry` joined the library: metrics, alerts, traces and logs in the
formats of Prometheus, Grafana and OpenTelemetry, which four designs each ask
for. Its answers to 168 queries and its alerts are the ones Prometheus gave.
`atlas.wasm` gained the arithmetic a compiler needs, compared with V8 bit for
bit, and now refuses code after a function's end, as V8 does.
Two faults got past all 31 outcomes. The compiler zeroed an array by the value
of an unrelated variable, and the parser it was used in happened to work. A
test of a two-line program found it, and every module the tests compile is now
given to V8 as well. A change that dropped a parameter was accepted where
nobody outside used the library, because the call was made with a number too
many and answered. The tests written for planted faults found that one, and a
call that does not fit is now refused.
1539 tests. C3 reopened as designed: 0.14.0 runs fifteen systems, and the
tree runs sixteen until 0.15.0 ships it.

After 0.14.0 (`4ffeb5d`) — 0.14.0 is published, uploaded on 2026-12-22,
and installing it from PyPI reports 15 systems and 118 rules, the figures
Stage 26 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.15.0, and C3 holds until the next adoption reopens it.

## 0.14.0 — 2026-12-22

- systems running: 15 of 40
- governance rules enforced: 118 of 265

Stage 26 (`a236e10`, merged in `d15d74e`) — the Scalable Economy AI Agent runs, the fifteenth
system, with all four of its rules enforced. Two of the rules are
instructions to a model, which a model can ignore, so code holds each reply to
them. Generated analysis code is read before it runs, and refused if it
imports anything but pandas and numpy, prints, reads a file or never sets
`answer`. The rest runs in a confined process with a time limit. A rewrite is
returned only if it holds the same numbers and dates as its source, by value.
The API key comes from the environment or a private `.env` file and reaches
only the model's address. The skills are MCP tools, and `--serve` offers them
over any CSV file to any MCP client. The run's stand-in model is wrong on
purpose, and OpenAI's service has not been called.
Two modules joined the library. `atlas.mcp` is an MCP server and client over
stdio, which six catalogued designs ask for. It writes the schemas FastMCP
1.30 writes, both official SDKs can use its server, and its client can use
theirs. `atlas.confine` is the Digital Housing Enterprise's confinement,
moved because a second system needed it. Moving it put a second file in each
container's image, and importing that file wrote a cache folder into the
image. The digest check refused to restart the container, which is what it is
for, and containers now start with bytecode writing off.
Two faults found by attacking the checks and not by running them. The fact
check read "two hundred sites" as two sites, and did not see "doubled" or
"half" at all. It now reads numbers in words and finds a fact too many when in
doubt. A column of codes such as `0123` was read as numbers and lost its
zeros. The stand-in for pandas was held to pandas 3.1.2 on 69 snippets, and 30
of those answers are kept for CI, which has no pandas.
1433 tests. C3 reopened as designed: 0.13.0 runs fourteen systems, and the
tree runs fifteen until 0.14.0 ships it.

After 0.13.0 (`6f00312`) — 0.13.0 is published, uploaded on 2026-12-22,
and installing it from PyPI reports 14 systems and 114 rules, the figures
Stage 25 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.14.0, and C3 holds until the next adoption reopens it.

## 0.13.0 — 2026-12-22

- systems running: 14 of 40
- governance rules enforced: 114 of 265

Stage 25 (`9eaba74` and `64a509d`, merged in `34a1cae`) — the Digital Housing Enterprise runs, the fourteenth
system, with all six of its rules enforced. Its 20 agents run as 27 processes
of their own, and from one brief they lay out, model, check, draw, sell and
secure a housing society of six houses. The run leaves `society.png` and
`society.glb` behind. Each process starts from an image whose digest is
checked, with an empty environment, and an audit hook refuses it files,
connections, processes and native code outside its container. It is not
Docker, and the module says what it does not isolate. The bus speaks the NATS
client protocol with permissions for each agent, and logs every message
before delivering it. SQLite triggers keep that log permanent, and it
restores three Redis nodes wiped with work in flight. The orchestrator signs
each patch and each release, once and for that change alone. It refuses a
patch that cuts off the ledger and steel the wind would overload. A patch
applied behind an older ACCEPT rule changes nothing, and VerifierAgent's
re-scan sends the gap round again. One designer hangs and one analyser dies,
and the side-cars give their tasks to replicas.
The evidence check learned to see into processes. It profiled only its own,
so the orchestrator, the side-cars and the confinement would all have counted
as never entered. `tests/child_trace.py` now runs in front of any package file
a system starts by itself, provided the file is byte for byte the package's
own. Python also turns profiling off inside audit hooks unless they ask for
it, which had hidden the confinement check a second time.
Three faults found by running it. The first draft hung for ever when every
replica was stuck, because the side-car counted a stuck replica as busy. A
task that killed every worker went round without end; it is now given up
after five attempts, and the run fails with a reason. The columns first stood
on fixed bases under a wind load nobody had derived, and no frame ever failed.
CI found a fourth, on Windows. The bus hung up on a wrong password before the
client had read why, and the reset destroyed the error. It now waits for the
client to finish, and the client reports a reset as the bus closing.
The work was held to outside tools while it was written. The frames match
OpenSees to the last digit reported, trimesh finds every solid closed, and
`nats-server`, `nats-py` and `redis-cli` all talk to the parts that imitate
them. The README's sentences about what is left to do are now checked too.
1381 tests. C3 reopened as designed: 0.12.0 runs thirteen systems, and the
tree runs fourteen until 0.13.0 ships it.

After 0.12.0 (`aa7f306`) — 0.12.0 is published, uploaded on 2026-12-20,
and installing it from PyPI reports 13 systems and 108 rules, the figures
Stage 24 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.13.0, and C3 holds until the next adoption reopens it.

## 0.12.0 — 2026-12-20

- systems running: 13 of 40
- governance rules enforced: 108 of 265

Stage 24 (`85420f7`, merged in `7b939df`) — the Nexus Play Entertainment Graph runs, the
thirteenth system, with all eight of its rules enforced. Puzzles, mini-games
and a room are chained through one activity graph. Players are clients over
loopback HTTP: the edge accepts only HS256 JWTs and rate limits each subject,
answering 429 with Retry-After. A room admits only a room token for that
room. The orchestrator checks every signed result before the graph moves,
so a forged result, a replayed nonce, a result for another node or a score
out of range leaves the session where it was. Developers' agents are real
WebAssembly modules, written byte by byte. Each is offered only the host
functions of the scopes it declares, and is refused at install for an
import outside them, WASI included, for a scope it never imports, or for an
unknown scope. An agent runs only inside one room event, on that event's
fuel. One that never returns is stopped at exactly its fuel, its reward is
discarded, and the room carries on. On the third solved puzzle the certified
`hint_bot` opens the locked vault through its room's reward edge, and an
agent unlocking any other node traps. Every activity goes through one bus
into a hash-chained SQLite log standing in for ClickHouse. The nightly job
retrains edge weights from that log alone, refuses a tampered log, and gets
the same weights from a copy. A purchase counts only when the log holds the
agent's offer of that item at that price in the buyer's room. It is split
`price * 70 // 100` to the developer in a hash-chained double-entry ledger.
Each session goes to the cleanest grid, read from a loopback server that
answers electricityMap's endpoint in its shape, and skips a zone it cannot
read. The mark "Nexus Play Certified: <AgentName>" is granted after a battery
of events, and only for the module certified. An uncertified agent's use of
it never reaches the room.
The sandbox moved into the library. The Sovereign Agent's WebAssembly
interpreter is now `atlas.wasm`. It gives a module only the host functions it
is offered, at the signatures offered, and charges fuel for each host call.
The Sovereign Agent offers it none. Node.js found a bug in it on the first
day. `Asm.unless` wrote its condition before the block it guarded, where a
block cannot reach it. The interpreter ran it, because it does not validate
operand stacks, and V8 refused the module. The condition now goes inside
the block, the gap is stated in the module's docstring, and the tests run
every agent the system hosts in V8 as well. The run's own players also
tripped the rate limiter until they paced themselves at its refill rate,
which is the behaviour a well-made client has anyway. 1313 tests. C3
reopened as designed: 0.11.0 runs twelve systems, and the tree runs thirteen
until 0.12.0 ships it.

After 0.11.0 (`c7ba67c`) — 0.11.0 is published, uploaded on 2026-12-20,
and installing it from PyPI reports 12 systems and 100 rules, the figures
Stage 23 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.12.0, and C3 holds until the next adoption reopens it.

## 0.11.0 — 2026-12-20

- systems running: 12 of 40
- governance rules enforced: 100 of 265

Stage 23 (`5582d64`, merged in `d664e61`) — the Sovereign Agent runs, the
twelfth system, with all seven of its rules enforced. One agent polls three
synthetic sources,
keeps the most salient events, consolidates them into a belief graph, and
chooses every action through a softmax policy with reward. Its seven skills
sit behind capability grants. With no grant a skill raises `Denied` before
its body runs, and over 48 ticks Deploy is denied five times, then runs
once the deploy grant arrives. A grant clears the penalties that denials
taught the policy for that scope, or the agent would never ask again. Rust's
guarantees become an audit. Before the agent starts, every module it
imports is read for raw memory access, code built from text and third-party
imports. Each skill and plugin is checked the same way before it registers,
and agent code may draw chance only from one seeded LCG. Five hostile
plugins are each refused for their reason before any of their code runs.
The journal replays from its seed to the same SHA-256 digest. A graph
network, an Elman RNN and a spiking reservoir train from scratch, with
gradients checked against finite differences. Deploy compiles the graph
network to a real WebAssembly module with no imports. A standard-library
interpreter runs it with bounds-checked memory that cannot grow and a fixed
budget of fuel, and its logits equal the Python model's bit for bit.
Node.js's engine runs the same bytes in the tests and agrees.
One finding outside the system. The audit refused to let the agent start.
`atlas.systems` imported every system at the top, though the registry
loads them by name, so each system's import closure held every other
system's code. That included the source-allocation pipeline's `exec`. The
eager import is gone, and a test holds the agent's closure to its own
modules. The mutation run then found the audit's own gap. It followed
`from atlas.systems import aegis` into the package but not into `aegis`,
while relative imports already followed the names they list. Both forms
are followed now. 1243 tests. C3 reopened as designed: 0.10.0 runs eleven
systems, and the tree runs twelve until 0.11.0 ships it.

After 0.10.0 (`8b154c8`) — 0.10.0 is published, uploaded on 2026-12-16,
and installing it from PyPI reports 11 systems and 93 rules, the figures
Stage 22 merged. `scripts/check_published.py --install --all` asked every
published artefact itself before this entry was written. The tree moves to
0.11.0, and C3 holds until the next adoption reopens it.

## 0.10.0 — 2026-12-16

- systems running: 11 of 40
- governance rules enforced: 93 of 265

Stage 22 (`13be3db`, `cb5e8e1`) — the Dockerized RAG Records Agent runs, the
eleventh system, with all five of its rules enforced. The run prints three
years of procurement records as PDF tables, with the mess public PDFs
carry, and reads them back with a standard-library PDF reader standing in
for Camelot. Repeated headers, footers and footnotes are dropped, wrapped
descriptions rejoined, and amounts and dates in several printed forms
parsed. All 1,260 records loaded into SQLite match what was printed.
An agent answers questions over them through one `sql_query` tool. The
model is a scripted OpenAI-compatible server, wrong on purpose.
Read-only SQL is a tokeniser that ignores literals and comments. It rejects
the ten listed keywords by name, anything not starting with SELECT or WITH,
and a second statement. Behind it, the connection is read-only and an
authorizer refuses everything but reading. Every query runs inside a
statement Python composes with a LIMIT of 501, so no query pulls more than
501 rows, and 500 are returned. SQLite compiles each query with EXPLAIN
before it runs, so an invented column, a syntax error or a read of the
schema table never runs. A sanity check names a compared value no record
holds, with the closest stored one, and the model corrects itself. Intent
is routed by code before any model is asked. A records question goes out
with the tool forced, and a request to change records is refused without
the model. Left to choose, the model answers with a figure it made up, and
the routed path answers from the records.
One finding outside the system. Six tests here, and the catalogue's
verifier, each spelled counts from their own table of number words, and
every table stopped at the largest count seen so far. This adoption failed
in five places for want of the word "eleven", not for a wrong figure, and
Stage 21 had patched one table by hand with "Twenty-one". One helper,
`tests.helpers.number_word`, now covers every count the project can reach,
and the verifier has its own equivalent. 1155 tests. Python 3.10 CI then
showed that `set_authorizer(None)` does not remove an authorizer before
3.11, so the test that the file itself is read-only installs one that
allows everything instead. C3 reopened as designed: 0.9.0 ran ten systems,
and the tree ran eleven until 0.10.0 shipped it.

After 0.9.0 (`49bf2f9`) — 0.9.0 is published, uploaded on 2026-12-16, and
installing it from PyPI reports 10 systems and 88 rules, the figures Stage 21
merged. `scripts/check_published.py --install --all` asked every published
artefact itself before this entry was written. The tree moves to 0.10.0, and
C3 holds until the next adoption reopens it.

## 0.9.0 — 2026-12-16

- systems running: 10 of 40
- governance rules enforced: 88 of 265

Stage 21 (`3f7b889`, `9c8de8d`) — the Real-Time Agent Source Allocation Pipeline
runs, the tenth system, with all eight of its rules enforced. The controller
and the sources are real HTTP servers on localhost. Leases last sixty
seconds on a clock the run controls, only the recorded owner may renew, and
twelve agents asking at once for one 100 requests per second source get
exactly three 30 requests per second leases. Every source is probed
immediately before anything is assigned to it.
Source policy lives in a content-addressed commit history standing in for
Git, and the controller changes a source only by applying a committed
revision. One invalid manifest refuses the whole revision. A CI stage runs
the agents' unit tests, lint and a security scan built on `atlas.secrets`,
and the build refuses a tree without a passing report for exactly that tree.
A rollout gate keeps a pipeline from completing until every pod is ready.
The eight rules rest on 29 new evidence citations, so 223 in all.
The page gives capacity only by example, so the module defines it: a lease
reserves the rate its agent declares, and a lowered capacity drains, with no
new lease and no renewal that keeps a source over. The `not owner` check
trusts the name a caller sends, as the page's controller does, and
authenticated identity is recorded as not built.
Rule 5, that agents hardcode nothing, is kept perfectly by code that does
nothing. So, as with AEGIS, it is proved by attempts that are refused: agent
code with a hardcoded endpoint, and with an embedded credential, never
reaches build.
Two findings outside the system. A ranking test asserted that the first
pick always carries more rules than the median candidate. The formula never
promised that, and it stopped holding when this adoption took the last fully
specified eight-rule page. The test now asserts what the formula guarantees:
more rules never rank lower with all else equal, and a page stating none
ranks last. And `atlas catalog --next | head` printed a BrokenPipeError
traceback, so the command CONTRIBUTING.md hands a newcomer crashed when
piped. It now ends quietly with status 141. Windows CI then showed that
Windows reports the closed pipe as `OSError` EINVAL, not as BrokenPipeError;
that also ends quietly, but only when stdout itself is the stream that broke.
36 mutants, 36 caught, eight of them vacuity mutants that remove a mechanism
outright. Three survived the first run and each exposed a test gap: every
owner name differed in its first letter, nothing showed that marking a
source unavailable takes it out of rotation, and nothing showed that a new
rollout terminates the old pods. C3 reopened as designed: 0.8.0 ran nine
systems, and the tree ran ten until 0.9.0 shipped it. 1104 tests.

After 0.8.0 (`3c0cdf3`) — 0.8.0 is published, uploaded on 2026-12-15, and
installing it from PyPI reports 9 systems and 80 rules, the figures Stage 20
merged. `scripts/check_published.py --install` asked the published artefact
itself before this entry was written. The tree moves to 0.9.0, and C3 holds
until the next adoption reopens it.

## 0.8.0 — 2026-12-15

- systems running: 9 of 40
- governance rules enforced: 80 of 265

Stage 20 (`99f0597`) — the Financial System Stack AGI runs, the ninth
system: 9 of its 13 rules enforced and 4 declared unmet. The four are G1's
proofs in TLA+ and Lean, WebAssembly sandboxing, the security bundle (mTLS,
OAuth2, RBAC, KMS, encryption, rotation) and the compliance scope (KYC/AML
to GDPR). Each needs a proof assistant, a WebAssembly runtime, a cipher
suite or an auditor, and none is counted. Building RBAC and rotation and
ticking off the security rule would have turned a conjunction into a sample.
The nine enforced rules rest on 33 new evidence citations, so 194 in all.
Two of them needed a definition the page does not give, and the module
states its own: the "reasoning" guardrail requires every rationale step to
cite a held premise, and a rule conflict is an allow overlapping a
restriction, never two restrictions.
Two findings. The selection metric ranked this system first on its 13 rules,
and four of them could not be kept by any code, so ranking by rule count
overstates what a system offers when its rules are organisational. And the
first run exposed a library sharp edge: a worker retries any tool
exception, so the gate's `PermissionDenied` ran twice. Attempt one
quarantined the answer, and attempt two failed on the state attempt one had
consumed, so the caller saw a `KeyError` instead of the refusal. The policy
worker now runs with `max_retries=0`, a regression test holds it there, and
the README's retries section names the hazard. C3 reopened as designed: 0.7.0
ran eight systems, and the tree ran nine until 0.8.0 shipped it. 24 mutants,
24 caught, five of them vacuity mutants that disable an instrument while
leaving every claim in place: a chain check that never breaks, a pointer
resolver that resolves anything, a conflict detector that finds nothing, a
red-team kernel that reports every probe refused, and a "weakened" stack that
is not weakened. 1016 tests.

Stage 19 (`997958b`) — 0.7.0 is published, and installing it from PyPI
reports 8 systems and 71 rules, the figures the README had been promising
for four stages. `scripts/check_published.py --install` asked the published
artefact itself before this entry was written.
Releasing exposed a flaw in `SPECIFICATION.md`'s C3, which I wrote. It said
the published version must equal the repository's, which this project's own
release rule forbids: the moment a version is published, the tree has to
move one ahead of it, so as phrased C3 could never hold. What must match is
what the two run, not what they are called. C3 now compares the newest
release's recorded figures with the live ones, and the specification's
status line for it is checked against that comparison, so adopting a ninth
system reopens C3 until it ships.
Mutation found the hole in that check before it shipped: broken to report
"holds" unconditionally, the comparison let a release one system behind
pass with the status still reading "holds", because nothing tested the
comparison itself. It is now a pure function held to fixtures, including a
release one system short and one rules short. 5 mutants, 5 caught, one of
them that vacuity mutant. 947 tests at the time.

## 0.7.0 — 2026-12-14

- systems running: 8 of 40
- governance rules enforced: 71 of 265

Stage 10 (`d828747`) — the contributor path tells the truth, and says so
under test: an AST detector over every blueprint outcome in the package,
flagging any whose condition is decided before the run starts; CONTRIBUTING.md
read back by `tests/test_contributing_figures.py`.

Stage 11 (`2878d85`, `fe1901a`) — the Omni Agent Harness runs, 8 of 8 rules
enforced. The coverage tripwire is retired in favour of figure-equality
tests. `AuditSink.for_correlation` returned two different row shapes
depending on the backing store. The shell runner was made
platform-independent after every Windows CI job raised `WinError 2`.

Stage 12 (`f677a85`) — the published surface becomes a checked claim:
this file, `tests/test_release_claims.py`, `scripts/check_published.py`,
and a CI job that runs the last of those against PyPI.

Stage 13 (`43b48f8`) — AEGIS runs, 16 of 16 rules enforced, and five of
those sixteen are rules an empty program would also keep. Each is built as
a refusal and proved by an attempt that fails, because an observed absence
cannot tell a system that refuses from one that never looks. Three guards
written with `atlas.verify.not_empty` turned out to be dead code — it is a
verifier predicate and raises nothing — and the Omni Agent Harness page was
found reporting six unmet *systems* where six was the count of unmet
*rules*.

Stage 14 (`a284635`) — the coverage figure stops resting on prose. Until
now `Mechanism.implemented` was `bool(self.mechanism)`, so a rule counted as
enforced once somebody wrote a sentence about it, and the strongest check in
the suite was that the sentence exceeded twenty characters. A ninth system
that enforced nothing — tools returning `refused: True` as a dictionary
value, mechanisms citing `SignalBus.halt`, which has never existed here —
raised the figure to nine systems and 75 rules and broke twenty tests,
every one of them arithmetic or word-count bookkeeping. Each enforced rule
now carries `evidence`: callables resolved against the package and asserted
to have been entered while that system ran. Mining the citations out of the
prose instead was tried twice and abandoned, at 44 and 62 of 71 depending
on how generous the pattern was — the generous one reading the words "Hub"
and "Retention" as class references. Three kinds of name turned out not to
qualify: data, a bare class, and the function a rule *blocks*, since a
refused tool never runs and its absence from the trace is the rule being
kept.

Stage 15 (`fe7553e`) — the path a newcomer follows becomes a checked
claim, because Stage 14 broke it. Making `evidence` mandatory changed what
`implemented` means and left every surface that *teaches* that definition
describing the old one: `atlas catalog <slug> --registration` offered a
single slot and a comment reading "an empty mechanism means the rule is not
kept", and CONTRIBUTING's registering section said to fill in each
mechanism. A contributor following either exactly got a system whose every
rule reported unmet — the documented route to adopting a system could not
reach "enforced" at all. Measured, not supposed: the scaffolded entry was
filled in as instructed and `implemented` came back false.
The same class as the generated approver wired open in Stage 7 — the code
handed to adopters is where the library's rules go unapplied to themselves —
so the fix is not a patch to the text. `tests/test_scaffold.py` now reads,
by AST, which fields `Mechanism.implemented` consults, and requires each to
be named in the comments the generator prints, to be separately necessary,
and the generated entry filled in exactly as its own comments instruct to
reach enforced. A requirement added to that property later fails the suite
until onboarding teaches it.
Mutation found two holes in those new tests, both mine. The documentation
check read the whole generated text, which contains `evidence=()` as
syntax, so it held however wrong the explanation was — near-unfailable, the
same shape as Stage 11's scale-invariant outcomes; it reads only the comment
lines now. And the type dispatch matched substrings, so `"str"` matched
`tuple[str, ...]` and deleting the tuple filler handed `evidence` a string,
which is truthy: the vacuity mutant survived. 6 mutants, 6 caught after both
were fixed. 901 tests.

Stage 16 (`5bfced2`) — every figure in this project's prose is checked for
truth and nothing checked whether the prose could be read. The README held
a single sentence of 694 words: 57 commas, no full stop, 58 separate claims
in one breath, and I had been adding clauses to it each stage, including the
two above. It passed the whole suite, because the claims in it were all
true. `tests/test_prose_is_readable.py` bounds prose sentences at 80 words,
a bound measured rather than chosen: across the four documents there were
366 prose sentences and exactly one over 80 words, the next longest being
74. The sentence is kept verbatim as a fixture the extractor must flag, and
the extractor is floored so a broken one fails rather than passes. In the
catalogue repository the same change made groups data recorded by the run,
which retired a constant that an assertion compared with a table while
neither was compared to the script: it claimed eight groups where eleven
run, and `Contributing` had gone undocumented since it was added. 7
mutants, 7 caught, three of them vacuity mutants.

Stage 17 (`5d2b221`, `403e614`) — the project states what it is worth, and the
statement is held to the code. `SPECIFICATION.md` is the verdict and the
definition of done: the five conditions that would satisfy the goal, each
phrased so a script can decide it, and what is measurably missing from
each. `tests/test_specification_figures.py` checks every figure in it,
including the arithmetic of its own projection — an earlier draft of that
projection read "~60 total, so ~60 more", which is one number read two
ways. Writing those checks caught a real error in the document on their
first run: "17 of the 29 rule-bearing systems name no tools" was the count
over all 32, and the figure for the 29 is 14.
The condition that had no code behind it was C4. For fifteen stages the
answer to "which system should I adopt?" lived in my reasoning, was
re-derived by hand each time, and no contributor could reach it; the naive
form of it, ranking by mean rules per page, had three times put a near-empty
page first. `catalog.candidates()` and `atlas catalog --next` are that
ranking as code, with the term that favours already-built tooling kept but
documented as nearly inert, because tool names across these 40 systems
barely overlap. The readability bound was also widened from two documents
to all five, checked against the directory rather than a hand-kept list —
the Stage 15 defect, one surface held to a rule and the others not. 15
mutants, 15 caught; the ranking and prose mutants were each re-run against
their own module alone, to confirm the module written for them does the
work. 942 tests.

Stage 18 (`4b38915`) — the release was attempted and refused, which is
how this was found. `publish.yml`'s last gate before an upload unpacks the
sdist and runs its own test suite; run by hand before cutting 0.7.0, it
came back with 2 failures and 52 errors. `MANIFEST.in` shipped `README.md`
and none of the other documents, so every test that reads one by path broke
the moment the artefact was unpacked — `test_contributing_figures.py`,
`test_release_claims.py` and `test_fraction_claims.py` among them, three
modules that predate the stages which noticed. The gate had been red since
roughly Stage 10 and nobody knew, because it fires only on a release or a
manual dispatch and none has been cut since 0.6.0.
The project's recurring shape in its least obvious form yet: not a check
that cannot fail, but a check nobody runs. The suite verified every figure
in these documents and never verified that the documents were in the
package those figures describe.
So `tests/test_sdist_is_self_contained.py` asserts the dependency where it
runs on every commit: it collects the root documents the test modules name
as string literals in their own source and requires `MANIFEST.in` to ship
each, rather than keeping a second list by hand. 6 mutants, 6 caught, two
vacuous, and the mutant that reverts `MANIFEST.in` to exactly what was
shipping fails it. 945 tests. All four publish gates verified by hand:
suite, `twine check` on both artefacts, the unpacked sdist running 945
tests, and the version the tag must match.

## 0.6.0 — 2026-12-06

- systems running: 6 of 40
- governance rules enforced: 47 of 265

A sixth system runs: the SPIM Agent Hub, 18 of 20 rules enforced. Its rule
7 is reported unmet rather than papered over — `Atlas.worker` hands every
worker the runtime's single budget, so the design's per-agent 30-second
wallclock bound cannot be expressed.

## 0.5.1 — 2026-12-06

- systems running: 5 of 40
- governance rules enforced: 29 of 265

Two defect classes closed: the bus now refuses a second holder for any
worker name, and every constructor keyword that is not also a live
attribute refuses rather than binding silently. Error messages became a
measured surface — 15 of 52 raise sites now say what to do, and a test
resolves every API name they mention against the real object.

## 0.5.0 — 2026-12-06

- systems running: 5 of 40
- governance rules enforced: 29 of 265

The AURGUS control plane runs, 10 of 12 rules enforced, chosen because its
subject *is* governance. Two library defects found by adopting it: a worker
named `orchestrator` silently took the runtime orchestrator's bus replies,
and `atlas.approver = gate` bound a dead attribute while the old gate kept
deciding.

## 0.4.0 — 2026-12-05

- systems running: 4 of 40
- governance rules enforced: 19 of 265

`atlas.blueprint`: a system declares its outcomes up front, and an outcome
that is declared and never reached fails the run. Before this, the headline
"all N checks held" counted whatever happened to execute.

## 0.2.0 — 2026-12-04

- systems running: 2 of 40
- governance rules enforced: 11 of 265

`atlas/systems/` — a registry that states, as checkable data, which designed
governance rule each implementation keeps. Neither system writes inside its
own installed package.

## 0.1.0 — 2026-12-04

- systems running: none; the `atlas systems` command arrived in 0.2.0
- governance rules enforced: not yet measured

The library: policy ordering, the approval gate, containment, the audit
trail, memory tiers, the bus, retries and budgets.
