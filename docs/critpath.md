# critpath: when will the project really be finished?

A project plan gives one finish date, as if every task took exactly as long as
planned. They never do. `critpath` reads your plan, plays it out thousands of
times, and tells you how likely each date is, which tasks decide it, and what
could win time back.

It reads plans from **Microsoft Project** (saved as XML) and **Primavera P6**
(XER or XML). It runs on your computer, needs nothing but Python 3.10 or newer,
and sends nothing anywhere.

## 1. Install it

```bash
pipx install atlas-governed
```

## 2. Try it on a made-up project

```bash
critpath sample
```

This writes a school under construction, two finished projects, and a report
from the site, into the folder `critpath-sample`.

## 3. Ask for the odds

```bash
critpath forecast plan.xml --history finished-1.xml --html report.html
```

![The plan says 21 December, and the odds say January](critpath/forecast.svg)

The plan says 21 December. The odds say that this will not happen, and that
the electricians are the reason. On the finished projects they took longer than
planned, and `critpath` learned that from them.

The page has the same as charts:

![How often each finish date came up, with the promised date at the far left](critpath/odds.svg)

![Each task as planned and as it is likely to go](critpath/tasks.svg)

To ask about another date, add `--by 2027-01-15`.

## 4. Look for ways to win time

Say which trades can do their areas in any order. No file knows that, and
concrete does not wait for opinions. `critpath suggest plan.xml` lists the
trades that you can choose from.

```bash
critpath suggest plan.xml --history finished-1.xml --any-order Electrical
```

![Two ways to finish earlier: another order, or a second crew](critpath/suggest.svg)

Each way was tested against the plan as it is, with what happened on the
finished projects. What does not win half a day, in 8 of 10 trials, is not
shown.

## 5. Decide

```bash
critpath apply plan.xml proposal.json --out new-plan.xml
```

It shows what would change, and asks you. Only a person at a terminal can say
yes. Your plan is never changed: the new one is another file, in the same
format. Open it in Microsoft Project or Primavera, and look at it there.

## For an AI app

```bash
claude mcp add plan -- critpath serve /path/to/plan.xml
```

The app can then ask for the odds, for what is wrong with the plan, and for
ways to win time. It cannot change anything.

## What the site knows

A file such as this one, given with `--site`, tells `critpath` what has happened
since the plan was saved:

```yaml
date: "2026-10-02"
progress:
  - {task: "Raise the frame, North wing", left: 1.5}
deliveries:
  - {task: "Raise the frame, East wing", arrives: "2026-10-30", what: steel}
weather:
  - {days: ["2026-10-05"], stops: [Steel]}
```

## How far you can trust it

- It was tested on 400 made-up buildings whose crews keep to a known pattern.
  Dates given 8 chances in 10 were met in about 8 of 10. Real sites have
  surprises that no earlier project had, so take the odds as the better case.
- It learns from finished tasks that have a planned time: a baseline in
  Microsoft Project, or the planned duration in Primavera. Without at least 12
  of them it says "Assumed", and then it is a guess with a chart.
- The dates it works out were compared with those of MPXJ, a library that reads
  and schedules both programs' files, on 62 plans. They were the same but in
  four: in two, work would have begun before the project did, and in two MPXJ
  contradicts itself. It has not been tried with files saved by Microsoft
  Project or Primavera themselves.
- It treats a "must start on" date as "not before". It does not split tasks,
  level resources, or follow links to other files. `critpath check plan.xml`
  says what it left out.
- A second crew costs money, and `critpath` does not know how much.
