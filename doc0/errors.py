"""
Errors doc0 reports to the user as a short message, without a traceback.

Internal module: not re-exported from ``doc0``.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["Doc0Error", "ConfigError", "LayoutError", "UnmanagedFilesError"]


class Doc0Error(Exception):
    """
    A problem with the project or its docs folder that the user must fix.

    The CLI prints the message and exits with status 1, without a traceback.
    """


class ConfigError(Doc0Error, ValueError):
    """
    pyproject.toml is not valid TOML, or holds an invalid value.
    """


class LayoutError(Doc0Error, RuntimeError):
    """
    No known project layout applies, or the configured module is missing.

    Also a ``RuntimeError``, which is what doc0 raised before this class
    existed.
    """


class UnmanagedFilesError(Doc0Error):
    """
    doc0 would overwrite or delete files it did not generate.
    """

    def __init__(self, paths: list[Path]) -> None:
        self.paths = paths
        listing = "\n".join(f"  - {path}" for path in paths)
        super().__init__(
            "doc0 would overwrite or delete these files, which it did not generate:\n"
            f"{listing}\n"
            "Move them away, or run again with --force to let doc0 take them over."
        )
