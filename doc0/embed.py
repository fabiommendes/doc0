"""
What the adapters share to embed the output of another documentation tool
(rustdoc, TypeDoc) in the site.

Internal module: not re-exported from ``doc0``. The tool runs after Sphinx
(``LanguageAdapter.post_build``), with the look of the doc0 theme, and its
pages are copied into the HTML output.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as module_version
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

__all__ = [
    "FONTS_DIR",
    "FONTS_DESTINATION",
    "THEME_CSS",
    "PALETTE_START",
    "PALETTE_END",
    "palette_css",
    "copy_fonts",
    "doc0_version",
    "escape_rst",
    "locked",
    "read_text",
    "write_if_changed",
]

#: The fonts of the doc0 theme, which the embedded stylesheet loads from
#: ``doc0-fonts/`` next to it.
FONTS_DIR = Path(__file__).parent / "_sphinx_theme" / "static" / "fonts"

#: Where the fonts go, relative to the embedded API directory: the ``url()``
#: of the stylesheet.
FONTS_DESTINATION = "doc0-fonts"

#: The doc0 theme stylesheet, whose palette the embedded pages reuse.
THEME_CSS = Path(__file__).parent / "_sphinx_theme" / "static" / "doc0.css"

#: Comments around the color palette in ``doc0.css``.
PALETTE_START = "/* doc0-palette:start */"
PALETTE_END = "/* doc0-palette:end */"


def palette_css(tool_css: str) -> str:
    """
    The stylesheet of an embedded tool: the palette of the doc0 theme (the
    part of ``doc0.css`` between its palette markers), then ``tool_css``, which
    sets the tool's own variables from it.

    Raises ``ValueError`` if the markers are missing.
    """
    theme = THEME_CSS.read_text(encoding="utf-8")
    _, start, rest = theme.partition(PALETTE_START)
    palette, end, _ = rest.partition(PALETTE_END)
    if not (start and end):
        raise ValueError(f"{PALETTE_START} ... {PALETTE_END} not found in {THEME_CSS}")
    return palette + tool_css


def copy_fonts(api_dir: Path) -> None:
    """
    Copy the fonts of the doc0 theme to ``api_dir / "doc0-fonts"``.
    """
    shutil.copytree(FONTS_DIR, api_dir / FONTS_DESTINATION)


def doc0_version() -> str:
    """
    The installed doc0 version, or ``"unknown"`` from a source checkout.
    """
    try:
        return module_version("doc-zero")
    except PackageNotFoundError:  # run from a source checkout, not installed
        return "unknown"


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """
    Hold an exclusive lock on the file ``path`` (created if missing), which
    other processes wait for. Without ``fcntl`` (Windows), there is no lock.
    """
    if fcntl is None:  # pragma: no cover - Windows
        yield
        return
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_text(path: Path) -> str | None:
    """
    The content of ``path``, or ``None`` if it does not exist.
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def write_if_changed(path: Path, content: str) -> Path:
    """
    Write ``content`` to ``path`` unless it already has it (keeps the
    modification time, which build tools watch). Returns ``path``.
    """
    if not path.is_file() or path.read_text(encoding="utf-8") != content:
        path.write_text(content, encoding="utf-8")
    return path


def escape_rst(text: str) -> str:
    """
    Escape the characters of ``text`` that reST would read as markup, and
    join its lines.
    """
    return re.sub(r"([\\*`|_\[\]<>])", r"\\\1", " ".join(text.split()))
