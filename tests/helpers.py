"""Test helpers.

Temp directories live inside the repo rather than the system temp folder: the
sandbox used to develop this permits writes under the workspace and denies
deletes elsewhere, which would show up as teardown errors unrelated to the code.
"""
from __future__ import annotations

import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

BASE = Path(__file__).resolve().parent.parent / ".testtmp"


@contextmanager
def temp_workspace() -> Iterator[Path]:
    BASE.mkdir(parents=True, exist_ok=True)
    path = BASE / uuid.uuid4().hex[:10]
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
