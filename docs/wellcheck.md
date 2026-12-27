# wellcheck: has it been quiet for too long?

Somebody you love lives alone. You do not want a camera in their home, and
neither do they. `wellcheck` uses the motion sensors and door contacts that a
home already has. It learns how long it is usually quiet at each time of the
day, and calls the family when it is quiet for longer.

It works with **Home Assistant**, on a computer in that home. There is no
account and no cloud, and it needs nothing but Python 3.10 or newer.

**It is not an alarm button and not a medical device.** It notices after hours
what a button says at once. Who may fall needs a button too.

## 1. Install it

```bash
pipx install atlas-governed
```

## 2. Try it on a made-up home

```bash
wellcheck sample
```

```bash
wellcheck check history.csv --door front_door
```

![When it asks at each time of day, and how well that would have worked](wellcheck/check.svg)

`check` goes through the days that are over, each time knowing only the days
before. So you see what it would have done before you rely on it. With `--html
report.html` you get a page with this chart:

![Blue is the longest quiet at each time of day, and orange is when it asks](wellcheck/day.svg)

At night it waits for hours. After breakfast it does not.

## 3. Try it on the real home

In Home Assistant, open **History**, choose the motion sensors and the door that
leads out, and download the file. Its own database works as well:

```bash
wellcheck check home-assistant_v2.db --door front_door --html report.html
```

It needs 14 days to say anything, and three weeks to say how well it does. Home
Assistant forgets after ten, so you may have to begin and wait.

## 4. Set it up, together

Do this with the person who lives there. It is theirs to decide, and the last
question is for them to answer.

In Home Assistant, choose your name, **Security** and **Long-lived access
tokens**, and make one. Put it into the file `.wellcheck/token` in your home
folder. Then:

```bash
wellcheck setup
```

It lists the sensors it found and the phones that have the Home Assistant app.
You say which door leads out, and who is called first, second and third.

```bash
wellcheck run
```

This has to go on running. Start it when the computer starts, as you would any
other program.

## What then happens

![First Ada is asked, then Mina is called, then Sam, who looks after it](wellcheck/calls.svg)

- **The person is asked first**, if their phone has the app. Moving about is an
  answer.
- **After ten minutes the family is called**, one after the other, until
  somebody presses "I am looking after it". After the last it begins again.
- **If still nothing moves for an hour, it calls again.** It ends when somebody
  moves about, or when one of you says that all is well.
- **If it cannot see, it says so.** A dead battery is not taken for a quiet home.

A sensor that is made to notice falls can be named in `wellcheck.yaml`, as
`falls: [binary_sensor.bathroom_fall]`. Then nobody waits: the family is called
at once, and only a person can end it.

## It belongs to who lives there

```bash
wellcheck pause 3
```

```bash
wellcheck stop
```

`pause` ends the watching for some hours, and the family is told. `stop` ends it
for good and deletes what was recorded. Neither asks why. The family sees when
something is wrong, and not when somebody got up, went out or came home.

## How far you can trust it

- It was tried on the records of **24 homes that had no part in making it**,
  8,750 days of volunteers' lives. In the middle one, a stop between 8 and 20
  o'clock was noticed within **2 hours and a quarter** half of the time. One
  fixed limit for the whole day would have taken 4 hours.
- Over day and night it was 3 and a half hours half of the time, and 5 hours in
  9 of 10. In those worst cases the fixed limit is a little faster, with 4 hours
  and 40 minutes. Nobody can tell sleep from trouble at three in the morning.
- It would have asked **twice a month** for nothing, and called the family
  **once or twice**. In one home it was more than four times. It aims at one call a
  month, and real life has more surprises than that.
- `scripts/measure_care.py` in the project does all of this again, with the same
  public records.
- It has run with Home Assistant 2026.2 and stand-ins for the phones. It has not
  yet watched over anybody.

## What it cannot do

- **Tell two people apart.** With a partner or a large dog at home, somebody
  moves while another lies on the floor.
- **See a fall just after coming home.** When a door has opened and next to
  nothing moves, it takes the person to be out, and waits for twelve hours or
  more.
- **Work without power or network.** Then it is silent. If the person agrees to
  one word a day to the family, a day without it shows that something stopped.
- **Know who said yes.** It asks the person who lives there, and believes the
  keyboard. Watching somebody who has not agreed is wrong, and in many places a
  crime.
