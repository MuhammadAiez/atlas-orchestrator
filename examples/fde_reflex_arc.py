"""Kept so that `python examples/fde_reflex_arc.py` still works.

The implementation moved into the package - atlas/systems/fde_reflex_arc.py -
so that it ships in the wheel and `atlas systems run` can reach it from an
ordinary `pip install`. This is a two-line shim, not a copy.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas.systems.fde_reflex_arc import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
