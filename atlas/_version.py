"""The single place the version is written.

It was in three: ``pyproject.toml``, ``atlas/__init__.py`` and the planner's
HTTP User-Agent, which still said 0.1.0 while the package said 0.2.0. A
leaf module with no imports can be read by any of them without a cycle, and
a test asserts it matches the packaging metadata.
"""

__version__ = "0.11.0"
