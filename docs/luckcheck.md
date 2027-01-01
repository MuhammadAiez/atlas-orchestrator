# luckcheck: was it skill, or luck?

Somebody shows you a rule that would have turned 10,000 into 40,000. A video, a
friend, an AI. `luckcheck` tries it on old prices and answers two questions that
are usually left out: would you have had more by doing nothing, and would trades
that know nothing have done as well?

It is no advice. It places no orders and sends nothing anywhere. It needs a file
with prices, and nothing but Python 3.10 or newer.

Nothing to install: [Was it skill or luck?](was-it-luck.html) runs it in your
browser, and your file stays there.

## 1. Install it

```bash
pipx install atlas-governed
```

To try it on made-up prices, type `luckcheck sample` first.

## 2. Test a rule

You need a CSV file with a date and a closing price for each day. Most brokers and
exchanges let you save one. If there is a choice, take adjusted prices.

```bash
luckcheck check harbour.csv --hold "price > average(200)"
```

![The rule earned less than holding, and its timing was no better than chance](luckcheck/check.svg)

`--hold` is to be in the market while something is true. You can also say when to
buy and when to sell:

```bash
luckcheck check harbour.csv --buy "rsi(14) < 30" --sell "rsi(14) > 70"
```

`luckcheck rules` lists what a rule can say. It has no word for tomorrow, so a
rule cannot know the future by mistake. That is the most common fault of ideas
that look wonderful.

What you see is after fees, 0.1 percent of each buying and each selling unless you
say `--fee`. An order is filled one day after the rule decided.

## 3. How it tells luck from skill

It keeps the trades as they are, as many and as long, and moves them to other
days. None of these knows anything. If many of them do as well, your rule did not
show that it knows more.

With `--picture` it draws them as a cloud:

![The rule in red ends below holding, and inside the cloud](luckcheck/picture.svg)

## 4. Trying many is how people fool themselves

Try sixteen rules, show the best, and it looks like skill. So say what you tried,
and the best one is held against the best of sixteen that know nothing:

```bash
luckcheck check harbour.csv --hold "average(a) > average(b)" --vary a=5,10,20,50 --vary b=60,100,150,200
```

![The best of sixteen looks good, until all sixteen are counted](luckcheck/vary.svg)

These prices are made up. There is nothing to know in them. The best rule still
earned much more than holding, until the day on which somebody would have chosen
it.

If you tried others before, say how many: `--tried 30`.

## 5. Test what somebody says they traded

```bash
luckcheck trades harbour.csv guru.csv
```

![A list that nobody can have traded](luckcheck/guru.svg)

The list needs a date and a side, buy or sell. With prices in it, `luckcheck` also
asks whether there were such prices on that day, and whether somebody always
bought at the lowest. Only all or nothing can be tested, and no short selling.

## 6. Let your AI use it

```bash
luckcheck setup Prices/
```

It prints one line for Claude Code, and an entry for Claude Desktop, Cursor and
others that speak MCP. The app can read the price files in that folder, and no
others.

An AI can try fifty rules in a minute and tell you about the best. So the server
counts what it tries on each file, and asks more of each further one. It counts
until the app is closed.

## How far you can trust it

We tried it on 114 shares with up to twenty years of daily prices.

- **It seldom cries wolf.** With the days of each share shuffled, no rule can know
  anything. It called 3.9 percent of 1,123 trials more than luck, where up to 5
  are to be expected.
- **It is not fooled by the best of many.** On shuffled days, the best of 16
  averages looks like skill in 15.8 percent of the shares if one keeps quiet about
  the others. `luckcheck` was fooled in 1.8 percent.
- **It misses small skill.** A rule that really earns 0.1 percent more on each of
  its days was found in 42 percent of the shares, and one with 0.2 percent in
  80. With few years or few trades it finds hardly anything. "No better than
  chance" means that nothing was shown, and not that there is nothing.
- **Ten famous rules on the real prices** were ahead of holding in 7.5 percent of
  the trials, and more than luck in 2. But the worst fall was smaller in 87
  percent, since who is outside half of the time falls less.
- The best of 16 averages beat holding in 44 shares during the first two thirds of
  the time. Afterwards it still did in 7 of these.
- The 114 are companies that are large today. That makes holding look better than
  it was for somebody who had to choose twenty years ago.
- Its sums agree with those of pandas, `ta` and `backtesting.py`.
  `scripts/measure_luckcheck.py` in the project does the rest again.

## What it cannot do

- **Say what will happen.** Also a rule that was more than luck can stop working
  tomorrow.
- **Find prices.** It loads nothing from the internet.
- **Test within a day.** It takes one price a day.
- **Know what a dividend was,** unless the prices are adjusted for it.
- **Test several shares together,** short selling, options or borrowed money.
- **Know what you tried** and did not say.
