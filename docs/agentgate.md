# AgentGate: see and control what your AI apps do

Apps such as Claude Desktop, Cursor, VS Code and Claude Code can start small
programs called **MCP servers**. A server gives the AI tools: read a file, send
a message, run a command. The app starts it with your rights, so it can do
what you can do.

AgentGate stands in between. It lets through what a policy allows, and writes
every call down.

![An app reaches a server directly, or through AgentGate](agentgate/how.svg)

Nothing to install: [What can my AI app do?](what-can-my-ai-do.html) looks at your
app's settings in your browser, and they stay there.

The program itself runs on your computer only. There is no account, nothing is sent anywhere,
and it needs nothing but Python 3.10 or newer.

## 1. Install it

```bash
pipx install atlas-governed
```

`uv tool install atlas-governed` works as well. Do not use `uvx` or `pipx run`
for this. They make a copy that may be deleted later, and your apps could then
not start the gate.

## 2. Look, without changing anything

```bash
agentgate
```

It finds the servers that your apps start, and says what is worth a look. It
does not start or change any of them.

![Two servers that are not protected, and two warnings](agentgate/status.svg)

It also says what your servers could do **together**. One reads your files and
another opens web pages. Then one bad page is enough to give your files away: it
can hold an order to the AI, and the AI cannot tell that order from yours. For
65 common servers AgentGate knows this without starting them, and it says how to
close the way. Of other servers it knows nothing, and says nothing.

## 3. Turn it on

```bash
agentgate on
```

It says what it will do and asks first. Then quit your app and open it again.

![Both servers are protected, and three tools are blocked](agentgate/on.svg)

A server that does not start, or does not work through the gate, is left as it
was.

## 4. See what was blocked, and change your mind

```bash
agentgate blocked
```

![Two blocked calls, and how to allow one of them](agentgate/blocked.svg)

Allow a tool, or allow it for one folder only, or block one:

```bash
agentgate allow notes share_note
```

```bash
agentgate allow files write_file --in ~/Documents/drafts
```

```bash
agentgate block files move_file
```

A change holds at once. There is no need to start your app again.

`agentgate tools` lists every tool and whether it can be used. `agentgate log`
shows the latest calls, and `agentgate report` opens the whole log as a page:

![Every call with its time, tool, decision and reason](agentgate/report.png)

## 5. Turn it off

```bash
agentgate off
```

Each app gets its file back as it was, to the character. If you have changed
the file since, only the servers' entries are put back.

## The three profiles

| | Reads | Saves files | Runs commands, deletes, pays, sends | Files with credentials |
|---|---|---|---|---|
| **watch** | yes | yes | yes | yes |
| **balanced** | yes | yes | blocked | blocked |
| **strict** | yes | blocked | blocked | blocked |

`balanced` is what you get. To see what your apps do before you block
anything, start with `watch`:

```bash
agentgate on --profile watch
```

Every profile writes each call down, with credentials taken out. What you have
allowed or blocked yourself is kept when you change the profile.

## If something is wrong

- **A tool that you need is gone.** It is blocked and hidden from the AI. See
  `agentgate tools`, then `agentgate allow SERVER TOOL`.
- **A server gained a tool after an update.** `balanced` and `strict` block
  what nobody has looked at. Run `agentgate on` again, which looks at it.
- **You edited the policy and nothing works.** A policy with a mistake in it
  blocks everything. `agentgate` says where the mistake is, and
  `agentgate reset` puts the file aside and writes a new one.
- **The log is damaged**, after a power cut for example. No server behind the
  gate starts until you say that you have seen it: `agentgate log --start-over`
  keeps the old log and begins another.
- **Your app keeps its servers in another file.**
  `agentgate on --file FILE` takes any that lists them under `mcpServers` or
  `servers`.
- **You want to delete AgentGate.** Run `agentgate off` first. Your apps start
  the gate, and could not find it.

Everything it keeps is in the folder `.agentgate` in your home folder: the
policy, the log, and copies of the files it changed until you turn it off.

## What it cannot do

- What servers can do together is known for common ones only. It was read from
  their packages and not tried, and a later version may do more.
  [`scripts/read_servers.py`](../scripts/read_servers.py) looks it up again.
- It judges a tool by its name, its description and its arguments. A server
  that means harm can call a tool anything. Only run servers that you trust,
  and treat the gate as the second lock and not the first.
- The server itself is not confined. It is a program with your rights, and the
  gate only sees what the app asks of it.
- An AI that can run commands on your computer, through its app and not
  through a server, can also change the policy.
- A server that is reached by an `https://` address is listed and not
  protected.
- It has been used with the official MCP servers and inside Claude Code. It
  has not been tried inside Claude Desktop, Cursor or VS Code by its author.
  Their files are read and written as their documentation describes.

For your own rules, conditions and tests, see the top of
[`agentgate_policy.py`](../atlas/systems/agentgate_policy.py).
