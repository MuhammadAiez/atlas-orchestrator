# sqlguard: let an AI read your database, and nothing more

An AI that can ask your database questions is useful. An AI that can also
delete a table, read the salaries or bring the server down with one careless
query is not. `sqlguard` stands in between. It works with **SQLite** and
**PostgreSQL**, and with any app that takes MCP servers, such as Claude
Desktop, Cursor, VS Code and Claude Code.

![An app asks sqlguard, which checks each query before the database sees it](sqlguard/how.svg)

It runs on your computer, needs nothing but Python 3.10 or newer, and sends
nothing anywhere.

## 1. Install it

```bash
pipx install atlas-governed
```

## 2. Try it yourself

```bash
sqlguard query shop.db "SELECT id, name, email, city FROM customers"
```

![An answer with marks in place of names and e-mail addresses](sqlguard/query.svg)

This is what an AI would see. Names, addresses, telephone numbers and the like
are replaced by marks. The AI can use a mark in its next question, such as how
many orders `[EMAIL_1]` has, and never learns who that is.

A query that would go through too much is refused before it starts:

![A sum over 250,000 rows is refused, with what would help](sqlguard/large.svg)

So is one that does anything but read:

![DROP TABLE is refused](sqlguard/drop.svg)

## 3. Add it to your AI app

```bash
sqlguard setup shop.db --name shop
```

It prints what to paste, for Claude Code, Claude Desktop and Cursor. It changes
nothing itself. To keep a table out of sight, name it:

```bash
sqlguard setup shop.db --name shop --hide salaries
```

For PostgreSQL, give the address without the password:

```bash
sqlguard setup postgres://reader@db.example/shop --name shop
```

The password goes in the variable `PGPASSWORD`. A password in the command
itself is refused, because every program on your computer could read it there.

Then put [AgentGate](agentgate.md) in front of it as well, if you like, with
`agentgate on`. It writes down every call that your app makes.

## What it holds a query to

| | |
|---|---|
| Statements | One, beginning with SELECT, WITH or VALUES |
| Rows that any step goes through | 100,000 (`--limit`) |
| Time | 15 seconds (`--seconds`), over at most 3 tries |
| Rows given back | 200 (`--rows`) |
| Functions | Those that the database promises change nothing |
| Answers kept | 300 seconds, in memory or in Redis (`--redis`) |

Every query is written to `.sqlguard/log.jsonl` in your home folder, with its
SHA-256 and without the values in it. The log shows if somebody changed it.

## What it cannot do

- It finds personal data by its form and by the names of columns. A name in a
  column called `notes` is not found. Hide a table that must not be read.
- Somebody who may ask many questions can narrow down a value that they are
  not shown.
- For SQLite the number of rows is worked out and not measured. The time limit
  catches what that misses.
- It is the second lock. The first is a database user that has been granted
  nothing but `SELECT`, on the tables it needs.
- With `--redis`, Redis holds the answers as they are, before the marks.
- It has been used with PostgreSQL 16, and inside Claude Code behind
  AgentGate. Other versions of PostgreSQL and other apps have not been tried.
  Its tests pass with versions of SQLite from 3.33 to 3.53.
