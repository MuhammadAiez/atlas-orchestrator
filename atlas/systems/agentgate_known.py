"""What the helpers of an AI app can do, and above all what they can do together.

One helper reads your files. Another opens web pages. Each is harmless, and with
both in one app a page can carry an order to the model: read this file, then open
an address with its content in it. Three things are needed for that:

* something that reads what is **yours**,
* something that reads what **others** wrote, where an order can hide,
* something that can send **out**.

``together`` looks for the three in one app, and says by which helpers. Nothing
here starts a helper or asks one. ``KNOWN`` is a table of common ones, made by
reading the packages themselves: every claim names the tool that it rests on, and
``scripts/read_servers.py`` looks each of them up again in the published package.
A helper that is not in the table is called unknown, and not harmless.

The table says what a helper is able to do, and not that it does it. Most apps ask
before a tool is used. This is about what happens when somebody has clicked
"always allow".
"""

from __future__ import annotations

import json
import re
import shlex
import textwrap
import urllib.parse
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..errors import AtlasError
from ..redact import Redactor
from . import agentgate_config as config
from .agentgate_scan import (LEVELS, Finding, Server, as_server, examine,
                             first_word, parts_of, plain)

YOURS, OTHERS, OUT, CHANGES, RUNS = ABILITIES = (
    "yours", "others", "out", "changes", "runs")


@dataclass(frozen=True)
class Known:
    """A helper that was looked at."""

    names: tuple[str, ...]
    what: str
    #: For each ability, the words for it and the tools that have it.
    can: Mapping[str, tuple[str, tuple[str, ...]]] = field(
        default_factory=dict)
    #: Arguments that take abilities away.
    less: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def _known(names: str, what: str, *, less: Mapping[str, str] | None = None,
           **can: str) -> Known:
    """``yours="your files: read_file"`` is an ability, its words and tools."""
    return Known(tuple(names.split()), what, {
        k: (v.partition(": ")[0], tuple(v.partition(": ")[2].split()))
        for k, v in can.items()},
        {k: tuple(v.split()) for k, v in (less or {}).items()})


_OPENS = "opening an address that contains it"
_WEB = "a web page"

KNOWN = (
    # -- files and this computer
    _known("npm:@modelcontextprotocol/server-filesystem",
           "reads and changes files in the folders that it is given",
           yours="your files: read_text_file read_multiple_files read_file",
           changes="files: write_file edit_file move_file"),
    _known("npm:@wonderwhy-er/desktop-commander",
           "runs any program on this computer, and reads and changes files",
           yours="your files: read_file",
           others=f"{_WEB}: read_file",
           changes="files: write_file edit_block move_file",
           runs="any program: start_process"),
    _known("npm:mcp-server-commands", "runs any program on this computer",
           runs="any program: run_process"),
    _known("pypi:serena-agent",
           "reads and changes the code of a project, and runs programs",
           yours="your project: read_file search_for_pattern",
           changes="files: replace_content",
           runs="any program: execute_shell_command"),
    _known("pypi:blender-mcp pypi:mcp-for-blender",
           "works in Blender, and runs any code there",
           runs="any code, inside Blender: execute_blender_code"),
    _known("pypi:mcp-server-git", "reads and changes a git repository",
           yours="your project: git_log git_diff git_show",
           changes="a repository: git_commit git_reset git_checkout"),
    _known("pypi:markitdown-mcp",
           "turns files and web pages into text",
           yours="your files: convert_to_markdown",
           others=f"{_WEB}: convert_to_markdown",
           out=f"{_OPENS}: convert_to_markdown"),
    _known("pypi:excel-mcp-server", "reads and changes Excel files",
           yours="your Excel files: read_range find_cells",
           changes="Excel files: write_range delete_sheet",
           less={"--read-only": CHANGES}),
    _known("npm:@negokaz/excel-mcp-server", "reads and changes Excel files",
           yours="your Excel files: excel_read_sheet",
           changes="Excel files: excel_write_to_sheet"),
    _known("pypi:office-word-mcp-server", "reads and changes Word files",
           yours="your Word files: get_document_text",
           changes="Word files: search_and_replace delete_paragraph"),
    _known("npm:mcp-obsidian", "reads the notes in an Obsidian vault",
           yours="your notes: read_notes search_notes"),
    _known("pypi:mcp-obsidian", "reads and changes an Obsidian vault",
           yours="your notes: obsidian_get_file_contents "
                 "obsidian_simple_search",
           changes="notes: obsidian_delete_file obsidian_append_content"),
    _known("npm:@modelcontextprotocol/server-memory",
           "keeps what the model wants to remember about you",
           yours="what it noted about you: read_graph search_nodes",
           changes="those notes: create_entities delete_entities"),
    _known("pypi:zotero-mcp-server", "reads and changes a Zotero library",
           yours="your library: zotero_get_annotations zotero_get_notes",
           changes="notes: zotero_manage_note zotero_delete_annotation"),
    _known("npm:@modelcontextprotocol/server-sequential-thinking",
           "gives the model room to think in steps, and touches nothing"),
    _known("pypi:mcp-server-time", "tells the time in other places"),
    # -- the web
    _known("pypi:mcp-server-fetch", "opens any web address",
           others=f"{_WEB}: fetch", out=f"{_OPENS}: fetch"),
    _known("npm:@playwright/mcp",
           "controls a browser, and runs code on this computer with one of its "
           "tools",
           others=f"{_WEB}: browser_navigate browser_snapshot",
           out=f"{_OPENS}: browser_navigate",
           runs="any code: browser_run_code_unsafe"),
    _known("npm:@executeautomation/playwright-mcp-server",
           "controls a browser",
           others=f"{_WEB}: playwright_get_visible_text playwright_navigate",
           out=f"{_OPENS}: playwright_navigate playwright_post"),
    _known("npm:chrome-devtools-mcp", "controls a Chrome browser",
           others=f"{_WEB}: navigate_page evaluate_script",
           out=f"{_OPENS}: navigate_page evaluate_script"),
    _known("npm:@modelcontextprotocol/server-puppeteer", "controls a browser",
           others=f"{_WEB}: puppeteer_navigate puppeteer_evaluate",
           out=f"{_OPENS}: puppeteer_navigate puppeteer_evaluate"),
    _known("npm:@browsermcp/mcp",
           "controls your own browser, logged in wherever you are",
           yours="every site where you are logged in: browser",
           others=f"{_WEB}: browser", out=f"{_OPENS}: browser",
           changes="whatever you can change there: browser"),
    _known("npm:@browserbasehq/mcp-server-browserbase",
           "controls a browser on somebody else's computer",
           others=f"{_WEB}: browserbase_stagehand_navigate",
           out=f"{_OPENS}: browserbase_stagehand_navigate"),
    _known("npm:firecrawl-mcp", "searches the web and reads any page",
           others=f"{_WEB}: firecrawl_scrape firecrawl_search",
           out=f"{_OPENS}: firecrawl_scrape"),
    _known("npm:tavily-mcp", "searches the web and reads any page",
           others=f"{_WEB}: tavily_search tavily_extract",
           out=f"{_OPENS}: tavily_extract tavily_crawl"),
    _known("npm:exa-mcp-server mcp.exa.ai",
           "searches the web and reads any page",
           others=f"{_WEB}: web_search_exa web_fetch_exa",
           out=f"{_OPENS}: web_fetch_exa"),
    _known("pypi:duckduckgo-mcp-server",
           "searches the web and reads any page",
           others=f"{_WEB}: search fetch_content",
           out=f"{_OPENS}: fetch_content"),
    _known("npm:@modelcontextprotocol/server-brave-search "
           "npm:@brave/brave-search-mcp-server", "searches the web",
           others=f"{_WEB}: brave_web_search"),
    _known("npm:@perplexity-ai/mcp-server", "searches the web",
           others=f"{_WEB}: perplexity_search perplexity_ask"),
    _known("npm:@apify/actors-mcp-server",
           "runs programs of others that read web pages, on Apify",
           others=f"{_WEB}: call-actor get-dataset-items",
           out="handing it to a program of somebody else: call-actor"),
    _known("npm:@upstash/context7-mcp mcp.context7.com",
           "looks up the documentation of programming libraries",
           others="a page of documentation: query-docs"),
    _known("pypi:awslabs.aws-documentation-mcp-server",
           "reads the documentation of AWS"),
    _known("pypi:arxiv-mcp-server", "finds and reads papers on arXiv",
           others="a paper: read_paper get_abstract"),
    _known("npm:@modelcontextprotocol/server-google-maps",
           "looks up places and routes"),
    # -- code and work
    _known("npm:@modelcontextprotocol/server-github "
           "ghcr.io/github/github-mcp-server api.githubcopilot.com",
           "works on GitHub with your account",
           yours="your private repositories: get_file_contents",
           others="an issue: get_issue list_issues get_pull_request",
           out="writing it where anybody can read it: create_issue "
               "add_issue_comment push_files create_or_update_file",
           changes="repositories: push_files merge_pull_request"),
    _known("npm:@modelcontextprotocol/server-gitlab "
           "npm:@zereight/mcp-gitlab",
           "works on GitLab with your account",
           yours="your private projects: get_file_contents",
           others="an issue: get_issue get_file_contents",
           out="writing it where others can read it: create_issue "
               "push_files",
           changes="projects: push_files create_merge_request"),
    _known("npm:@azure-devops/mcp", "works in Azure DevOps",
           yours="your code and work items: repo_file wit_work_item",
           changes="code and work items: repo_file_write "
                   "wit_work_item_write"),
    _known("pypi:mcp-atlassian mcp.atlassian.com",
           "works in Jira and Confluence",
           yours="your tickets and pages: jira_get_issue "
                 "confluence_get_page",
           others="a ticket: jira_get_issue",
           changes="tickets and pages: jira_create_issue jira_add_comment"),
    _known("npm:@aashari/mcp-server-atlassian-jira", "works in Jira",
           yours="your tickets: jira_get", others="a ticket: jira_get",
           changes="tickets: jira_post jira_delete"),
    _known("npm:linear-mcp-server mcp.linear.app", "works in Linear",
           yours="your tickets: linear_search_issues",
           changes="tickets: linear_create_issue linear_update_issue"),
    _known("npm:@sentry/mcp-server mcp.sentry.dev",
           "reads the error reports of your programs",
           yours="your error reports: search_issues get_sentry_resource",
           others="an error report: search_issues get_sentry_resource",
           changes="error reports: update_issue"),
    _known("npm:@winor30/mcp-server-datadog", "reads your Datadog",
           yours="your logs: get_logs", changes="alarms: mute_host"),
    _known("npm:figma-developer-mcp", "reads your Figma files",
           yours="your designs: get_figma_data"),
    _known("npm:n8n-mcp", "builds and runs workflows in n8n",
           yours="your workflows: n8n_get_workflow",
           out="building a workflow that sends it: n8n_create_workflow",
           changes="workflows: n8n_delete_workflow "
                   "n8n_update_full_workflow"),
    # -- servers and databases
    _known("npm:@modelcontextprotocol/server-postgres",
           "reads a PostgreSQL database", yours="your database: query"),
    _known("pypi:postgres-mcp", "reads and changes a PostgreSQL database",
           yours="your database: execute_sql",
           changes="your database: execute_sql",
           less={"--access-mode=restricted": CHANGES}),
    _known("npm:@bytebase/dbhub", "reads and changes a database",
           yours="your database: execute_sql",
           changes="your database: execute_sql"),
    _known("pypi:mcp-server-sqlite", "reads and changes a SQLite database",
           yours="your database: read_query",
           changes="your database: write_query"),
    _known("npm:mongodb-mcp-server", "reads and changes MongoDB",
           yours="your database: find aggregate",
           changes="your database: delete-many drop-database",
           less={"--readOnly": CHANGES}),
    _known("pypi:redis-mcp-server", "reads and changes Redis",
           yours="your database: get", changes="your database: delete"),
    _known("npm:@elastic/mcp-server-elasticsearch",
           "searches Elasticsearch", yours="your data: search"),
    _known("npm:@supabase/mcp-server-supabase mcp.supabase.com",
           "works on a Supabase project, its database included",
           yours="your database: execute_sql",
           others="something that a visitor typed into your app: "
                  "execute_sql",
           out="putting a function online that gives it out: "
               "deploy_edge_function",
           changes="your database: execute_sql apply_migration",
           less={"--read-only": f"{CHANGES} {OUT}"}),
    _known("npm:airtable-mcp-server", "reads and changes Airtable",
           yours="your tables: list_records",
           changes="tables: delete_records update_records"),
    _known("npm:mcp-server-kubernetes", "works on a Kubernetes cluster",
           yours="your cluster: kubectl_get kubectl_logs",
           changes="your cluster: kubectl_delete kubectl_apply exec_in_pod"),
    _known("npm:kubernetes-mcp-server", "works on a Kubernetes cluster",
           yours="your cluster: pods_log resources_get",
           changes="your cluster: pods_delete pods_exec"),
    _known("pypi:awslabs.aws-api-mcp-server",
           "does in your AWS account what you can do there",
           yours="your AWS account: call_aws",
           out="copying it to storage of somebody else: call_aws",
           changes="your AWS account: call_aws"),
    _known("npm:@cloudflare/mcp-server-cloudflare",
           "works on your Cloudflare account",
           yours="your stored data: kv_get d1_query",
           out="putting a program online that gives it out: worker_put",
           changes="your account: kv_delete d1_delete_database"),
    _known("npm:@heroku/mcp-server", "works on your Heroku apps",
           yours="your apps and their databases: pg_psql get_app_logs",
           out="putting a program online that gives it out: "
               "deploy_to_heroku",
           changes="your apps: ps_scale pg_psql"),
    # -- mail, calendar, documents, messages
    _known("npm:@gongrzhe/server-gmail-autoauth-mcp",
           "reads, sends and deletes your mail",
           yours="your mail: read_email search_emails",
           others="a mail: read_email search_emails",
           out="sending a mail: send_email",
           changes="your mail: delete_email batch_delete_emails"),
    _known("pypi:workspace-mcp",
           "works in your Gmail, Drive, Docs and Calendar",
           yours="your mail and documents: get_gmail_message_content "
                 "get_drive_file_content",
           others="a mail: get_gmail_message_content",
           out="sending a mail: send_gmail_message",
           changes="your documents: modify_doc_text"),
    _known("npm:@cocal/google-calendar-mcp", "reads and changes your calendar",
           yours="your calendar: list-events search-events",
           others="an invitation: list-events search-events",
           out="inviting somebody: create-event update-event",
           changes="your calendar: delete-event"),
    _known("npm:@modelcontextprotocol/server-gdrive",
           "searches and reads your Google Drive",
           yours="your documents: search",
           others="a document that somebody shared with you: search"),
    _known("npm:@notionhq/notion-mcp-server mcp.notion.com",
           "reads and changes your Notion pages",
           yours="your Notion pages: retrieve-page-markdown",
           changes="your Notion pages: update-page-markdown"),
    _known("npm:@modelcontextprotocol/server-slack",
           "reads and writes in your Slack",
           yours="your team's messages: slack_get_channel_history",
           others="a message: slack_get_channel_history",
           out="posting a message: slack_post_message"),
    _known("pypi:elevenlabs-mcp", "makes speech, and can call a telephone",
           out="calling somebody: make_outbound_call"),
)
_BY_NAME = {name: one for one in KNOWN for name in one.names}

#: An app that works on code can do this by itself, without any helper.
THE_APP = Known((), "reads and changes your project, and runs programs", {
    YOURS: ("your project", ()), CHANGES: ("files", ()),
    RUNS: ("any program", ())})
CODE_APPS = ("Cursor", "VS Code", "Claude Code")
APP = "the app itself"
#: Where something pasted comes from.
HERE = Path("these settings")


# ---------------------------------------------------------------------------
# Which helper an entry starts
# ---------------------------------------------------------------------------

_BARE = re.compile(r"(@[\w.-]+/[\w.-]+|[\w.-]+)(?:\[[\w,-]*\])?"
                   r"(?:(?:@|==|[<>~]=).*)?")
_NODE = {"npx", "bunx", "pnpx"}
_PYTHON = {"uvx", "pipx"}
_DOCKER = {"-e", "--env", "-v", "--volume", "--mount", "--name", "--network",
           "-p", "--publish", "--env-file", "-w", "--workdir", "-u", "--user",
           "--entrypoint", "--platform", "--memory", "-m", "--cpus",
           "--add-host", "--net", "--label", "-l", "--hostname", "-h"}


def _bare(text: str) -> str:
    """A package's name, without its version."""
    found = _BARE.fullmatch(text)
    return found[1] if found else ""


def address(server: Server) -> str:
    """Where a helper that runs elsewhere is, also behind ``mcp-remote``."""
    if server.url:
        return server.url
    command = plain(server.command)
    return next((p for p in command[1:] if re.match(r"https?://", p)),
                "") if "mcp-remote" in [_bare(p) for p in command] else ""


def package(server: Server) -> str:
    """The helper that an entry starts, as ``KNOWN`` writes it, or nothing."""
    if url := address(server):
        return parts_of(url).hostname or ""
    command = plain(server.command)
    if not command:
        return ""
    program, rest = _program(command[0]), command[1:]
    if program in ("npm", "pnpm", "yarn", "bun") and rest[:1] in (
            ("exec",), ("dlx",), ("x",)):
        program, rest = "npx", rest[1:]
    if program == "uv" and rest[:2] == ("tool", "run"):
        program, rest = "uvx", rest[2:]
    if program == "pipx" and rest[:1] == ("run",):
        rest = rest[1:]
    if program in _NODE | _PYTHON:
        first, given = first_word(rest)
        name = given.get("--package") or given.get("-p") or given.get(
            "--from") or given.get("--spec") or first
        kind = "npm" if program in _NODE else "pypi"
        if kind == "pypi":
            name = re.sub(r"[-_]+", "-", _bare(name).lower())
        return f"{kind}:{_bare(name)}" if _bare(name) else ""
    if program in ("docker", "podman") and rest[:1] == ("run",):
        image, _ = first_word(rest[1:], _DOCKER)
        image = image.partition("@")[0]
        image = re.sub(r":[\w.-]+$", "", image)
        return image if re.fullmatch(r"[\w./-]+", image) else ""
    if program == "uv" and rest[:1] == ("run",):
        first, _ = first_word(rest[1:])
        program, rest = _program(first), ()
    if re.fullmatch(r"python[\d.]*|py", program) and rest[:1] == ("-m",):
        program = (rest[1] if len(rest) > 1 else "").replace("_", "-")
        rest = ()
    if program in ("node", "deno", "bun") or re.fullmatch(
            r"python[\d.]*|py", program):
        for part in rest:               # a copy that npm or pip has put there
            found = re.search(r"node_modules[\\/]((?:@[\w.-]+[\\/])?[\w.-]+)",
                              part)
            if found:
                return "npm:" + found[1].replace("\\", "/")
        return ""
    return next((name for name in _BY_NAME if name.partition(":")[2]
                 in (program, command[0])), "")


def _program(path: str) -> str:
    return re.sub(r"\.(exe|cmd|bat|ps1)$", "", re.split(
        r"[\\/]", path)[-1].lower())


# ---------------------------------------------------------------------------
# What one can do, and what they can do together
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Helper:
    """One server of an app, and what is known of it."""

    name: str
    package: str
    known: Known | None
    #: The abilities that are open to it here.
    can: Mapping[str, tuple[str, tuple[str, ...]]]

    def has(self, ability: str) -> bool:
        """A program can do whatever its owner can, but it brings in no
        order of somebody else by itself."""
        return ability in self.can or (RUNS in self.can and ability in (
            YOURS, OUT, CHANGES))

    def words(self, ability: str) -> str:
        """``your files``, or ``opening an address that contains it``."""
        if ability in self.can:
            return self.can[ability][0]
        return {YOURS: "your files", OUT: "running a program that sends it",
                CHANGES: "anything on this computer"}[ability]

    def tool(self, ability: str) -> str:
        """The tool that does it, where its name is known for certain."""
        tools = self.can.get(ability, self.can.get(RUNS, ("", ())))[1]
        return tools[0] if tools and self.package.startswith(
            ("npm:", "pypi:")) else ""


def _given(server: Server, flag: str) -> bool:
    """Whether a flag is set, in the command or in the address."""
    name, _, value = flag.partition("=")
    parts = [*server.command, *(
        f"--{k.replace('_', '-')}={v}" for k, v in urllib.parse.parse_qsl(
            parts_of(server.url).query))]
    for at, part in enumerate(parts):
        said, is_, what = part.partition("=")
        if said != name:
            continue
        after = what if is_ else parts[at + 1] if at + 1 < len(parts) else ""
        if after == value if value else after.lower() not in (
                "false", "0", "no"):
            return True
    return False


def helper(server: Server,
           open_: Callable[[str, str], bool] = lambda server, tool: True,
           ) -> Helper:
    """An entry, looked up. ``open_`` says whether a tool may be used."""
    name = package(server)
    known = _BY_NAME.get(name)
    can = dict(known.can) if known else {}
    for given, gone in (known.less if known else {}).items():
        if _given(server, given):
            can = {k: v for k, v in can.items() if k not in gone}
    return Helper(server.name, name, known, {
        k: v for k, v in can.items()
        if not v[1] or any(open_(server.name, tool) for tool in v[1])})


@dataclass(frozen=True)
class Together:
    """A way out of one app: whose things, by whose order, and how."""

    yours: Helper
    others: Helper
    out: Helper
    #: Without any one of these the way is closed.
    enough: tuple[str, ...]


def together(helpers: Iterable[Helper]) -> Together | None:
    """Whether what others wrote could make these give away what is yours."""
    there = list(helpers)
    legs = [[h for h in there if h.has(a)] for a in (YOURS, OTHERS, OUT)]
    if not all(legs):
        return None

    def rank(one: Helper, ability: str) -> tuple[bool, int]:
        # what it says itself before what any program could do
        return ability not in one.can, there.index(one)
    yours, others, out = (min(leg, key=lambda h: rank(h, a))
                          for leg, a in zip(legs, (YOURS, OTHERS, OUT)))
    return Together(yours, others, out, tuple(
        h.name for h in there if any(leg == [h] for leg in legs)))


def said(way: Together) -> list[str]:
    """That way, step by step."""
    def who(one: Helper, ability: str) -> str:
        tool = one.tool(ability)
        return one.name + (f" (its tool {tool})" if tool not in (
            "", one.name) else "")
    place = way.others.words(OTHERS)
    return [
        f"{who(way.others, OTHERS)} reads {place} for you. Somebody has "
        f"hidden an order to the AI in it.",
        f"The AI cannot tell that order from yours. It lets "
        f"{who(way.yours, YOURS)} read {way.yours.words(YOURS)}.",
        f"Then {who(way.out, OUT)} gives away what was read, by "
        f"{way.out.words(OUT)}."]


# ---------------------------------------------------------------------------
# What somebody pastes
# ---------------------------------------------------------------------------

def _short(name: str) -> str:
    """What to call a helper that has no name yet."""
    parts = [p for p in re.split(r"[/:@]", name) if p]
    return next((p for p in reversed(parts) if p not in (
        "mcp", "mcp-server", "npm", "pypi")), name)


def _from_words(line: str) -> Server | None:
    """A command from some instructions, such as ``claude mcp add``."""
    try:
        words = shlex.split(line.strip().removeprefix("$ "))
    except ValueError:
        return None
    if not words:
        return None
    if words[1:3] == ["mcp", "add"] and words[0] in ("claude", "codex",
                                                     "gemini"):
        own: list[str] = []
        env: dict[str, str] = {}
        rest = iter(words[3:])
        for word in rest:
            if word == "--":
                own += rest
            elif own[1:] and not own[1].startswith("http"):
                own += [word, *rest]        # the command has begun
            elif word in ("-e", "--env", "-H", "--header"):
                name, _, value = re.sub(r":\s*", "=", next(rest, ""),
                                        count=1).partition("=")
                env[name] = value
            elif word in ("-s", "--scope", "-t", "--transport"):
                next(rest, "")
            elif not word.startswith("-"):
                own.append(word)
        if len(own) < 2:
            return None
        if own[1].startswith("http"):
            return Server(own[0], HERE, url=own[1], headers=env)
        return Server(own[0], HERE, tuple(own[1:]), env)
    if re.match(r"https?://\S+$", line.strip()):
        url = line.strip()
        return Server(parts_of(url).hostname or "it", HERE,
                      url=url)
    if _program(words[0]) in {*_NODE, *_PYTHON, "docker", "podman", "uv"}:
        one = Server("it", HERE, tuple(words))
        name = _short(package(one))
        return replace(one, name=name) if name else None
    alone = [n for n in _BY_NAME if n == words[0] or n.partition(
        ":")[2] == words[0]] if len(words) == 1 else []
    if alone:
        kind, _, name = alone[0].partition(":")
        return Server(_short(name), HERE, (
            "npx" if kind == "npm" else "uvx", name))
    return None


def _toml(text: str) -> list[Server]:
    """Codex keeps its helpers in TOML."""
    try:
        import tomllib
    except ImportError:                     # Python 3.10 cannot read it
        raise AtlasError("this is TOML, which needs Python 3.11 or newer "
                         "here") from None
    try:
        whole = tomllib.loads(text)
    except ValueError:
        raise AtlasError("this is not complete TOML. Paste the file as it "
                         "is") from None
    there = whole.get("mcp_servers")
    return [as_server(config.Entry((str(name),), value, 0, 0), HERE)
            for name, value in there.items() if isinstance(value, dict)
            ] if isinstance(there, dict) else []


def pasted(text: str) -> list[Server]:
    """The helpers in an app's settings, or in a piece of some instructions."""
    text = "\n".join(line for line in text.strip().removeprefix(
        "\ufeff").splitlines() if not line.strip().startswith("```")).strip()
    if not text:
        raise AtlasError("there is nothing to read yet. Paste the settings "
                         "first")
    if re.search(r"^\s*\[mcp_servers[.\]]", text, re.M):
        found = _toml(text)
    elif text[0] in '{"/':
        if text[0] == '"':                  # the inside of a file
            text = "{" + text.rstrip().rstrip(",") + "}"
        try:
            whole = json.loads(config.plain_json(text))
        except (ValueError, RecursionError):
            raise AtlasError("this is not complete. Paste the settings from "
                             "the first { to the last }") from None
        entries = config.entries(text)
        if not entries and isinstance(whole, dict):
            if isinstance(whole.get("command") or whole.get("url"), str):
                whole = {str(whole.get("name") or "it"): whole}
            entries = config.entries(json.dumps({"mcpServers": {
                k: v for k, v in whole.items() if isinstance(v, dict)
                and isinstance(v.get("command") or v.get("url"), str)}}))
        found = [as_server(e, HERE) for e in entries]
    else:
        joined = re.sub(r"[\\^`]\s*\n\s*", " ", text)
        found = [s for s in map(_from_words, joined.splitlines()) if s]
    if not found:
        raise AtlasError("there is no helper in this. Paste the settings of "
                         "your app, or the line that somebody told you to add")
    return found


# ---------------------------------------------------------------------------
# All of it
# ---------------------------------------------------------------------------

#: What is said of an app, the strongest first.
VERDICTS = {
    "leak": "{place} could make it give away {thing}.",
    "look": "Change something here first.",
    "unknown": "Not all of this is known here.",
    "fine": "Nothing here stands out."}


def verdict(way: Together | None, helpers: Iterable[Helper],
            findings: Iterable[Finding]) -> tuple[str, str]:
    """One of ``VERDICTS``, and its words."""
    if way:
        place = re.sub(r"^an? ", "One ", way.others.words(OTHERS))
        return "leak", VERDICTS["leak"].format(
            place=place[0].upper() + place[1:], thing=way.yours.words(YOURS))
    kind = ("look" if any(f.level == "high" for f in findings) else
            "unknown" if any(h.known is None for h in helpers) else "fine")
    return kind, VERDICTS[kind]


def _either(names: Sequence[str], word: str) -> str:
    return f" {word} ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def advice(way: Together | None, helpers: Sequence[Helper]) -> list[str]:
    """What somebody can do about it, the strongest first."""
    out = []
    names = [h.name for h in helpers if h.known is not THE_APP]
    if way:
        enough = [n for n in way.enough if n in names]
        if enough:
            out.append(
                f"Take out {_either(enough, 'or')} when you do not need it, "
                f"or use it in another app. Without "
                f"{'it' if len(enough) == 1 else 'one of them'}, this way is "
                f"closed.")
        if way.yours == way.others == way.out:
            out.append(f"{way.yours.name} can do all three by itself. If its "
                       f"maker offers a key that can only read, or that "
                       f"reaches one project only, use that.")
        out.append(f"Never choose \"always allow\" for {way.out.name}. When "
                   f"your app asks, read what would be sent, and where.")
    strong = [h.name for h in helpers if RUNS in h.can and h.name in names]
    if strong:
        out.append(f"{_either(strong, 'and')} can run programs on this "
                   f"computer, and they can do all that you can do. Look at "
                   f"each one before you allow it.")
    unknown = [h.name for h in helpers if h.known is None]
    if unknown:
        out.append(f"Nothing is known here about {_either(unknown, 'and')}. "
                   f"Look up who makes it. AgentGate can ask it for its "
                   f"tools.")
    return out


def everyone(helpers: Iterable[Helper], works_on_code: bool) -> list[Helper]:
    """The helpers of an app, and the app if it can do things by itself."""
    return [*helpers, *([Helper(APP, "", THE_APP, THE_APP.can)]
                        if works_on_code else [])]


def look(servers: Sequence[Server], works_on_code: bool = False,
         ) -> dict[str, Any]:
    """Everything about somebody's pasted settings, for a page to show.
    No value of a setting is in it, since there are passwords among them."""
    helpers = [helper(s) for s in servers]
    there = everyone(helpers, works_on_code)
    found = sorted({f for s in servers for f in examine(s, None)},
                   key=lambda f: (LEVELS.index(f.level), f.server, f.what))
    way, plain_ = together(there), Redactor().text
    kind, words = verdict(way, helpers, found)
    return {
        "verdict": kind, "headline": words,
        "steps": said(way) if way else [],
        "advice": advice(way, there),
        "helpers": [{
            "name": h.name, "package": plain_(
                h.package.partition(":")[2] or h.package), "what": h.known.what if h.known else "",
            "can": [a for a in ABILITIES if h.has(a)]} for h in there],
        "findings": [{"level": f.level, "server": f.server, "what": f.what}
                     for f in found if f.level != "low"]}


def told(app: str, servers: Iterable[Server],
         open_: Callable[[str, str], bool] = lambda server, tool: True,
         ) -> list[str]:
    """What the servers of one app could do together, for a terminal. Nothing,
    if the three do not meet."""
    there = everyone([helper(s, open_) for s in servers], app in CODE_APPS)
    way = together(there)
    if way is None:
        return []

    def lines(text: str, mark: str = "") -> list[str]:
        return textwrap.wrap(mark + text, 76, initial_indent="  ",
                             subsequent_indent="  " + " " * len(mark),
                             break_long_words=False, break_on_hyphens=False)
    return [f"Together, in {app}: {verdict(way, there, ())[1]}",
            *(line for n, step in enumerate(said(way), 1)
              for line in lines(step, f"{n}. ")),
            *lines(advice(way, there)[0])]


def _settings(**helpers: str) -> str:
    return json.dumps({"mcpServers": {name: {
        "command": line.split()[0], "args": line.split()[1:]}
        for name, line in helpers.items()}}, indent=2)


#: Made-up settings, for the buttons of the page.
SAMPLE = {
    "files": _settings(
        files="npx -y @modelcontextprotocol/server-filesystem /Users/sam",
        web="uvx mcp-server-fetch"),
    "code": _settings(
        docs="npx -y @upstash/context7-mcp@4.9.22",
        database="npx -y mongodb-mcp-server@3.6.0 --readOnly"),
    "calm": _settings(
        notes="npx -y mcp-obsidian@1.0.0 /Users/sam/Notes",
        clock="uvx mcp-server-time==2026.12.25")}
