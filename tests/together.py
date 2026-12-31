"""Runs the demonstrations of all systems, several at the same time.

Each takes from no time to twenty seconds, and most of them wait more than they
work. One after the other they took longer than all other tests together, three
times over: once to see which code they enter, once on a console that knows no
Urdu, and once to see that their outcomes hold. The last two are one run now, and
as many systems run at a time as the computer has processors, up to four.

Every system still runs from beginning to end, in a process that is as good as
its own. A process that dies is an error here, and no missing answer.
"""
from __future__ import annotations

import functools
import io
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Callable, Iterable

from atlas import systems

from .helpers import temp_workspace


def together(work: Callable[[str], Any], slugs: Iterable[str],
             ) -> dict[str, Any]:
    """What ``work`` returns for each. It has to be a function of a module.

    The processes are begun anew instead of being copied from this one, which
    has threads by now, and as Windows and macOS do it anyway.
    """
    slugs = list(slugs)
    count = min(4, os.cpu_count() or 1, len(slugs))
    with ProcessPoolExecutor(count, multiprocessing.get_context(
            "spawn")) as pool:
        return dict(zip(slugs, pool.map(work, slugs)))


def on_a_console_of_1252(slug: str) -> tuple[int, str, str]:
    """The exit code of a run, what it printed, and what went to stderr. Its
    stdout is one of Windows, which cannot carry Urdu until it is told to."""
    printed, saved = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline=""), (
        sys.stdout, sys.stderr)
    sys.stdout, sys.stderr = printed, io.StringIO()
    try:
        with temp_workspace() as workspace:
            code = systems.get(slug).run(["--workspace", str(workspace)])
        printed.flush()
        return code, printed.buffer.getvalue().decode("utf-8"), \
            sys.stderr.getvalue()
    finally:
        sys.stdout, sys.stderr = saved


@functools.lru_cache(maxsize=1)
def said() -> dict[str, tuple[int, str, str]]:
    """Every system once, for all tests that ask."""
    return together(on_a_console_of_1252, (
        s.slug for s in systems.runnable()))
