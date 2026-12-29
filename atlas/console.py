"""Making non-ASCII output survive a console that does not expect it.

Two of the runnable systems print Urdu. Windows defaults stdout to cp1252,
which cannot encode Arabic script at all - not the glyphs, the bytes - so the
first line of Urdu output raised ``UnicodeEncodeError`` and the run died
before a single check was evaluated. CI found that; Linux never would, because
its default is already UTF-8.

The fix writes UTF-8 whatever the platform's default is. On a legacy console
the glyphs may still show as boxes, which is the terminal's business; the
bytes are right, and redirected output - what a test or a log reads - is
right.

Replacing the characters instead (``errors="replace"``) was the other option
and is worse. A system whose subject is Urdu would then print rows of question
marks, hold all its checks, and exit 0, having demonstrated nothing. Output
that cannot be written should fail loudly or be written correctly; it should
not be silently emptied of its content.
"""
from __future__ import annotations

import errno
import os
import sys
from typing import IO, Any

#: A horizontal rule in characters every encoding has. The box-drawing glyph
#: that used to be here is the one that broke the Windows job first.
RULE = "=" * 72
#: What a command returns when its reader has left: 128 + SIGPIPE.
GONE = 141


def use_utf8_stdout(stream: IO[Any] | None = None) -> bool:
    """Make ``stream`` (default ``sys.stdout``) encode as UTF-8.

    Returns True if the stream now encodes UTF-8, False if it could not be
    reconfigured - a stream replaced by something without ``reconfigure``,
    such as an ``io.StringIO`` under ``redirect_stdout``, which needs no
    encoding anyway. Never raises: a run must not die over its own logging.
    """
    target = sys.stdout if stream is None else stream
    reconfigure = getattr(target, "reconfigure", None)
    if reconfigure is None:
        encoding = getattr(target, "encoding", "utf-8") or "utf-8"
        return encoding.lower().replace("-", "") == "utf8"
    try:
        reconfigure(encoding="utf-8")
    except (ValueError, OSError, AttributeError):
        return False
    return True


def done(code: int) -> int:
    """The exit code, once everything is written. A reader that has left is
    found out here, and not when the interpreter ends."""
    sys.stdout.flush()
    return code


def reader_left(exc: BaseException) -> bool:
    """Whether this is only that nobody reads any more, as after ``| head``.

    A command then ends with ``GONE`` and no word. POSIX reports it as
    BrokenPipeError; Windows reports EINVAL, which other faults raise too, so
    it counts only if stdout itself can no longer be written.
    """
    if not isinstance(exc, BrokenPipeError):
        if not isinstance(exc, OSError) or exc.errno != errno.EINVAL:
            return False
        try:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return False
        except OSError:
            pass
    # Point stdout at devnull, or the interpreter's last flush raises the
    # same error again as a traceback.
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):
        pass
    return True


def banner(title: str) -> None:
    """A scene heading, in characters any console can encode."""
    print(f"\n{RULE}\n{title}\n{RULE}")
