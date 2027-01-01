"""Look up again what ``agentgate_known.py`` says about common MCP servers.

Every claim there names the tool that it rests on. This gets the newest version of
each package from npm and PyPI, reads its files in memory, and says which of those
names it cannot find any more. Nothing is installed, unpacked to disk or run.

    python scripts/read_servers.py                # all of them
    python scripts/read_servers.py mcp-server-git

That a name is there does not prove that the tool still does what it did. A server
that is reached by an address or as a container cannot be read this way. Where it
has a package as well, that is what was read.
"""

from __future__ import annotations

import concurrent.futures
import io
import json
import re
import sys
import tarfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from atlas.console import use_utf8_stdout  # noqa: E402
from atlas.systems.agentgate_known import KNOWN, Known  # noqa: E402

LARGEST = 80_000_000
TEXT = (".js", ".mjs", ".cjs", ".ts", ".py", ".json", ".md", "metadata",
        ".yaml", ".yml", ".txt")


def _get(url: str) -> bytes:
    if not url.startswith(("https://registry.npmjs.org/",
                           "https://pypi.org/",
                           "https://files.pythonhosted.org/")):
        raise ValueError(f"not a registry: {url}")
    asked = urllib.request.Request(url, headers={"User-Agent": "read-servers"})
    with urllib.request.urlopen(asked, timeout=60) as answer:
        data = answer.read(LARGEST + 1)
    if len(data) > LARGEST:
        raise ValueError("it is too large")
    return data


def published(name: str) -> tuple[str, str]:
    """The newest version of a package, and all the text in it."""
    kind, _, package = name.partition(":")
    if kind == "npm":
        about = json.loads(_get("https://registry.npmjs.org/"
                                + urllib.parse.quote(package, safe="@")
                                + "/latest"))
        version, url = about["version"], about["dist"]["tarball"]
    else:
        about = json.loads(_get(f"https://pypi.org/pypi/{package}/json"))
        version = about["info"]["version"]
        url = min(about["urls"], key=lambda u: (
            u["packagetype"] != "sdist", u["size"]))["url"]
    data, parts = _get(url), []
    if url.endswith((".whl", ".zip")):
        with zipfile.ZipFile(io.BytesIO(data)) as held:
            for entry in held.infolist():
                if entry.filename.lower().endswith(TEXT) \
                        and entry.file_size < LARGEST:
                    parts.append(held.read(entry))
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as held:
            for member in held:
                if member.isfile() and member.size < LARGEST \
                        and member.name.lower().endswith(TEXT):
                    found = held.extractfile(member)
                    parts.append(found.read() if found else b"")
    return version, b"\n".join(parts).decode("utf-8", "replace")


def looked_up(one: Known) -> tuple[list[str], list[str]]:
    """The versions read, and the tools that are in none of them."""
    versions, texts = [], []
    for name in one.names:
        if name.startswith(("npm:", "pypi:")):
            try:
                version, text = published(name)
            except (OSError, ValueError, KeyError) as exc:
                versions.append(f"{name} cannot be read: "
                                f"{type(exc).__name__}")
                continue
            versions.append(f"{name} {version}")
            texts.append(text)
    tools = {t for _, tools in one.can.values() for t in tools}
    whole = "\n".join(texts)
    return versions, sorted(t for t in tools if not re.search(
        rf"(?<![\w-]){re.escape(t)}(?![\w-])", whole))


def main(argv: list[str]) -> int:
    use_utf8_stdout()
    wanted = [k for k in KNOWN if not argv or any(
        n.partition(":")[2] in argv for n in k.names)]
    bad = 0
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        for versions, gone in pool.map(looked_up, wanted):
            wrong = bool(gone) or any("cannot" in v for v in versions)
            bad += wrong
            print(f"  {'LOOK' if wrong else 'ok  '}  {', '.join(versions)}"
                  + (f": not found: {', '.join(gone)}" if gone else ""))
    print(f"\n{len(wanted)} helpers, {bad} to look at again")
    return 1 if bad or not wanted else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
