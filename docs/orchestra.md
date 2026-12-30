# orchestra: let your old phones help

Most homes have a drawer with old phones in it. Each is still a small computer
with a battery, a screen and a voice. `orchestra` lets them help: they make your
photos smaller together, run a small program over a long list, and say a sentence
in the room where they are.

Nothing is installed on a phone. It scans a code, and its browser is the helper.
Your computer needs nothing but Python 3.10 or newer, and nothing leaves your
Wi-Fi.

## 1. Install it

```bash
pipx install atlas-governed
```

## 2. Make a folder of photos smaller

```bash
orchestra shrink Pictures/
```

It shows a code. Scan it with the camera of each phone that is in the same Wi-Fi,
tap **Join**, and leave the page open. The small copies go into a folder beside
the first one, called `Pictures (small)`. The originals are only read.

On Windows, a window may ask whether Python may use the network. Say yes for
private networks.

The place where a photo was taken is not in the small copy, and neither is
anything else that the camera wrote into it. That is good for sending them, so keep
the originals.

To try it first with made-up photos, type `orchestra sample`.

## 3. Who gets what

Usually helpers take turns. Then everybody waits for the slowest. `orchestra`
learns how fast each phone is, and writes it down for the next time.

![The same 24 photos on the same four phones: 187 seconds in turns, 40 seconds by what each can do](orchestra/score.svg)

- A phone that is not on a charger rests below 30 percent.
- If one goes dark or out of the house, another does its piece.
- Each photo that comes back is held against the original before it is kept: that
  it is a photo, its form and its size.

## 4. Say what to do

```bash
orchestra play Pictures/ --conductor
```

This code is for the phone that gives the orders. Tap the field, then the
microphone on the keyboard, and speak. You can also type a sentence at the
computer.

![Four sentences and what each is understood as. The last is refused, because part of it is not possible](orchestra/plan.svg)

- **It does all of a sentence or nothing.** "Shrink the garden photos and delete
  the originals" is not heard as "shrink the garden photos".
- **It says back what it understood** and waits for your yes before it runs a
  program or deletes what the last work made. "Undo that" never touches a file
  that was changed since.
- **"Stop" ends the work, but no reminder.** That takes a second "stop".

Somebody who cannot tap can use Voice Access on Android or Voice Control on an
iPhone: each button is called what is written on it.

## 5. Run your own program

Write a function in JavaScript that gets one line and returns one:

```bash
orchestra run primes.js numbers.txt
```

The first piece of each phone, and one in twelve after that, is done by another as
well. If they differ, a third decides. What a wrong phone said is all done again.

With one phone alone there is nobody to compare it with.

## 6. Let a model understand the rest

Without one it knows a few dozen ways to say things. If you have Ollama or
`llama.cpp` on your computer, it can ask that for the others:

```bash
orchestra play Pictures/ --model http://127.0.0.1:11434 --name qwen2.5:1.5b
```

The model can write nothing but a plan, with the folders and phones that you have.
What it made of your sentence is always said back first, because the right form
can still be the wrong plan.

## How far you can trust it

- **Four real browsers, slowed down 1, 2, 4 and 12 times,** made 40 photos
  smaller in 6.8 seconds in turns and in 2.5 seconds by what each can do. They ran
  on one computer. Between real phones the Wi-Fi takes time, too.
- **40 sentences that had no part in making it:** alone it understood 22, asked to
  rephrase 17, and got 1 wrong, which has been repaired. With Qwen 2.5 of 1.5
  billion parameters it was 33 right, 4 not understood and 3 wrong. We wrote these
  sentences ourselves, so yours may do worse.
- With the smaller model of half a billion, 8 of the 40 were wrong. Use a larger
  one.
- `scripts/measure_orchestra.py` in the project does it again.
- **It has not been tried on real old phones yet.** The page was tried in
  Chromium. If you try it, [tell us how it
  went](https://github.com/MuhammadAiez/atlas-orchestrator/issues).

## What it cannot do

- **Keep a secret in a strange Wi-Fi.** What goes between the phones and your
  computer is not encrypted, since a phone does not trust a certificate that a
  computer at home made for itself. Use it at home, and not in a café.
- **Work with the screen off.** A browser sleeps then. Set the screen to stay on.
- **Know the battery by itself.** A browser does not tell it here. So the page
  asks whether the phone is on a charger, and how full it is.
- **Be your only reminder.** If it is about medicine, have an alarm as well.
- **Run a large language model on ten phones.** What goes between them is far
  slower than what goes on within one, so that ten would be slower than one.
- **Understand other languages.** The sentences are in English.
