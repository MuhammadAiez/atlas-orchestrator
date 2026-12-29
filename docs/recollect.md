# recollect: find what you once told an AI

You have told ChatGPT, Claude and DeepSeek a great deal: what you planned, what
worked, who said what. Each keeps it to itself, and a new app knows none of it.
`recollect` reads the files in which they give you your own chats, keeps them on
your computer, and finds things in them.

There is no account, and `recollect` sends nothing anywhere. It needs nothing
but Python 3.10 or newer.

## 1. Install it

```bash
pipx install atlas-governed
```

To try it on the made-up chats of one person first:

```bash
recollect sample
```

It writes three files, and says what to type next.

## 2. Get your chats

Each of the three has a button for it in its settings, and sends you a link or
gives you a file:

| | Where to look |
|---|---|
| ChatGPT | Settings, Data controls, Export data |
| Claude | Settings, Privacy, Export data |
| DeepSeek | Settings, Data, Export data |

These buttons are moved now and then. Look for the word "export".

## 3. Read them in

You need not unpack anything:

```bash
recollect import chatgpt-export.zip claude-export.zip
```

![What was read, and in which chat a password or key was left out](recollect/import.svg)

It asks whether to keep them for good. Without a yes, **their text ends after 90
days**. A later export can be read in on top: what is known stays, and what went
on is brought up to date.

**Passwords and keys that you once pasted are left out**, and you are told where
they were. The company that you told them to still has them, so change them.

A folder of notes in Markdown or plain text can be read in the same way.

## 4. Find something

```bash
recollect find red cabin
```

![The chat, where it was and when, and what was said](recollect/find.svg)

The number at the front opens the whole chat:

```bash
recollect show 7
```

- Words in quotation marks have to stand together: `recollect find '"red cabin"'`.
- `--since 2026-03` and `--until 2026` keep to a time, and `--from claude` to one
  of the three.
- `--mine` looks only at what you said yourself.

You can write something down as well:

```bash
recollect note "The dentist is Dr Berg #permanent"
```

## 5. Let your AI apps ask it

```bash
recollect setup
```

It prints one line for Claude Code, and an entry for Claude Desktop, Cursor and
others that speak MCP. Then ask as you would ask a friend: "Which nights did I
book the cabin for?"

An app can search and read. It cannot change or delete anything. If it thinks
that something is worth keeping it can suggest it, and nothing is kept until you
have said yes:

```bash
recollect review
```

![Two suggestions of an app: one is kept, and one is not](recollect/review.svg)

**What an app reads here goes to the company that runs its model**, as all does
that you tell it. So you decide what it may read:

```bash
recollect mark 7 private
```

You still find what is private, and no app does. `import --private` marks a whole
file.

## What stays, and what goes

- **Text ends after 90 days**, counted from when it was read in, unless it is
  marked `#permanent`. The title and the dates stay, and for each week the sixty
  words that you used most. `recollect about` makes of them what you have lately
  talked about, and which weeks were unlike the ones before.
- **Deleted is deleted.** `recollect forget 7` overwrites the text in the file
  and in its index. It cannot reach a backup, or what a disk keeps by itself.
- **It is one file**, `.recollect/memory.db` in your home folder, which only you
  can open. It is not encrypted. If somebody else may use your account or your
  disk, turn on the encryption of the disk.

## How well it finds things

- [LongMemEval](https://arxiv.org/abs/2410.10813) is a public test in which each
  question has its own history of some fifty chats. The question is typed in as
  it stands. On 293 questions that had no part in making `recollect`, a chat with
  the answer was **first in 89% and among the first five in 98%**.
- If the answer was spread over several chats, all of them were among the first
  five in 77%.
- It is weakest with tastes. "What should I cook tonight?" shares no word with
  the chat in which you said that you dislike coriander, and there it was first
  in half of the cases.
- 3,000 long chats, or 36,000 messages, took under half a minute to read in, and a
  search took a tenth of a second.
- `scripts/measure_recollect.py` in the project does the test again.

## What it cannot do

- **Know that two words mean the same.** Who asks for "car" does not find
  "vehicle". Forms of English words are known, so "booking" finds "booked".
- **Read what was in pictures**, in files that you gave an app, or in what an app
  looked up. Of files only the name is kept, except for text that Claude puts into
  its export.
- **Find every secret.** It knows the forms of common keys, and what stands after
  a word such as "password". "My code is the name of my cat" is not found.
- **Promise that the files stay as they are.** All three change them at times.
  What could not be read is said, chat by chat. The newest form of DeepSeek's file
  was taken from DeepSeek's own program, and the others from descriptions by
  people who use them. If yours does not work,
  [tell us](https://github.com/MuhammadAiez/atlas-orchestrator/issues), without
  sending the file.
