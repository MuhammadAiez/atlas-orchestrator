"""Confine a Python process to a workspace, a program folder and a few addresses.

Two systems start processes they do not trust with the whole machine: the
Digital Housing Enterprise runs an agent in each, and the Scalable Economy
agent runs code a model wrote. Both call ``confine`` before anything else.
From then on the process may write only in its workspace, read only there, in
its program's folder and in the standard library, connect only to the
addresses it was given, and start nothing.

This file imports nothing outside the standard library and nothing from
``atlas``, so it can be copied beside a program that is started with
``python -I -S`` and imported there.

It is not a container and not a sandbox for hostile native code. The process
shares the host's kernel and user, there are no namespaces or cgroups, and
Python's own documentation says that audit hooks are not a security boundary.
A path's existence can still be learned, because ``os.stat`` raises no audit
event.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Iterable

#: Audit events that start a process, load native code or signal another one.
FORBIDDEN_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.fork",
                    "os.forkpty", "os.posix_spawn", "os.spawn",
                    "os.startfile", "os.kill", "os.killpg",
                    "signal.pthread_kill", "socket.bind", "socket.sendto",
                    "socket.sendmsg", "sqlite3.connect")
FORBIDDEN_PREFIXES = ("ctypes.", "winreg.", "_winapi.", "msvcrt.")
FORBIDDEN_IMPORTS = ("ctypes", "_ctypes", "_posixsubprocess", "cffi",
                     "multiprocessing")
#: Audit events whose leading arguments are paths they change.
PATH_EVENTS = {"os.remove": 1, "os.rename": 2, "os.rmdir": 1, "os.mkdir": 1,
               "os.link": 2, "os.symlink": 2, "os.chmod": 1, "os.chown": 1,
               "os.truncate": 1, "os.utime": 1, "os.chdir": 1}
#: Listing a folder is reading it: imports list the library's own.
LIST_EVENTS = ("os.listdir", "os.scandir")


def inside(path: Any, roots: Iterable[str]) -> bool:
    """Whether ``path``, with links followed, lies under one of ``roots``."""
    real = os.path.normcase(os.path.realpath(os.fsdecode(path)))
    for root in roots:
        base = os.path.normcase(os.path.realpath(root))
        if real == base or real.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def confine(workspace: str, program: str,
            allowed: Iterable[tuple[str, int]] = ()) -> None:
    """Confine this process for the rest of its life.

    Python's audit hooks cannot be removed once added. The hook refuses
    writes outside ``workspace``, reads outside it, the ``program`` folder
    and the standard library, connections to anything but ``allowed``, and
    anything that starts a process or loads native code.
    """
    addresses = {(host, int(port)) for host, port in allowed}
    readable = [workspace, program] + [p for p in sys.path if p]
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "open":
            path, mode, flags = args
            if isinstance(path, int) or path is None:
                return
            writes = bool((flags or 0) & writing) or (
                isinstance(mode, str) and any(c in mode for c in "wax+"))
            if not inside(path, [workspace] if writes else readable):
                raise PermissionError(
                    f"container: {'write' if writes else 'read'} outside the "
                    f"container refused")
        elif event == "socket.connect":
            address = args[1]
            if not isinstance(address, tuple) \
                    or (address[0], address[1]) not in addresses:
                raise PermissionError(
                    "container: connection outside its network refused")
        elif event == "import":
            if str(args[0]).split(".")[0] in FORBIDDEN_IMPORTS:
                raise PermissionError("container: native code refused")
        elif event in LIST_EVENTS:
            path = args[0] if args and args[0] is not None else "."
            if isinstance(path, int) or not inside(path, readable):
                raise PermissionError(
                    "container: read outside the container refused")
        elif event in PATH_EVENTS:
            for path in args[:PATH_EVENTS[event]]:
                if path is None or isinstance(path, int):
                    path = "."
                if not inside(path, [workspace]):
                    raise PermissionError(
                        "container: a path outside the workspace refused")
        elif event in FORBIDDEN_EVENTS or event.startswith(
                FORBIDDEN_PREFIXES):
            raise PermissionError(f"container: {event} refused")

    sys.addaudithook(hook)
