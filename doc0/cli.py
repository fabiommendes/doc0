"""
CLI commands for the doc0 package.
"""

import logging
import traceback
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from .base import Doc0
from .errors import Doc0Error
from .theme import ThemeError

__all__ = [
    "main",
    #: Standalone commands
    "init",
    "test",
    "build",
    "serve",
]

app = typer.Typer(
    name="doc0",
    help="Generate documentation with zero configuration.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

#: The `--theme` option shared by `init`, `build` and `serve`. Validation
#: happens in `Doc0.load` (via `doc0.theme.resolve_theme`), not here, so an
#: invalid value -- from the flag or from pyproject.toml -- is reported the
#: same way.
ThemeOption = Annotated[str | None, typer.Option("--theme", help="Select the Sphinx theme")]
ForceOption = Annotated[
    bool,
    typer.Option("--force", help="Overwrite or delete docs files that doc0 did not generate"),
]
StrictOption = Annotated[
    bool,
    typer.Option(
        "--strict", help="Fail if a submodule can't be imported, and on Sphinx warnings"
    ),
]
RootOption = Annotated[
    Path | None,
    typer.Option("--root", help="Project root (default: the current directory)"),
]


def _load(root: Path | None, theme: str | None = None, strict: bool = False) -> Doc0:
    """
    Load the project, converting an invalid theme into a clean CLI usage
    error (exit code 2, no traceback) instead of a bare ValueError.

    ``typer.BadParameter`` is used rather than ``click.UsageError``: this
    typer version vendors its own click fork internally (``typer._click``)
    and only recognizes exceptions from that fork, not from the standalone
    ``click`` package. ``typer.BadParameter`` is a public re-export of that
    fork's ``UsageError`` subclass, so it's caught the same way.
    """
    try:
        return Doc0.load(root or Path.cwd(), theme=theme, strict=strict)
    except ThemeError as exc:
        raise typer.BadParameter(str(exc)) from exc


@contextmanager
def _user_errors() -> Generator[None]:
    """
    Report problems in the user's project without doc0's own traceback:
    ``Doc0Error`` as a message, and a failed import of the project's code
    as that code's traceback. Both exit with status 1.
    """
    try:
        yield
    except Doc0Error as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    except (ImportError, SyntaxError) as exc:
        if not any(note.startswith("doc0:") for note in getattr(exc, "__notes__", [])):
            raise
        typer.echo("error: could not import the project:", err=True)
        typer.echo("".join(traceback.format_exception(exc)).rstrip(), err=True)
        raise typer.Exit(1) from exc


def _run[T](action: Callable[[], T]) -> T:
    with _user_errors():
        return action()


@app.command()
def init(
    theme: ThemeOption = None, force: ForceOption = False, strict: StrictOption = False,
    root: RootOption = None,
) -> None:  # fmt: skip
    """
    Generate the Sphinx project in docs/, without building it.
    """
    doc = _run(lambda: _load(root, theme, strict))
    _run(lambda: doc.init(force=force))


@app.command()
def test(strict: StrictOption = False, root: RootOption = None) -> None:
    """
    Run the doctests of the documented modules.
    """
    doc = _run(lambda: _load(root, strict=strict))
    if status := _run(doc.test):
        raise typer.Exit(status)


@app.command()
def build(
    theme: ThemeOption = None, force: ForceOption = False, strict: StrictOption = False,
    root: RootOption = None,
) -> None:  # fmt: skip
    """
    Build the documentation for the current project.
    """
    doc = _run(lambda: _load(root, theme, strict))
    if status := _run(lambda: doc.build(force=force)):
        raise typer.Exit(status)


@app.command()
def serve(
    theme: ThemeOption = None, force: ForceOption = False, strict: StrictOption = False,
    root: RootOption = None,
) -> None:  # fmt: skip
    """
    Serve the documentation in the live server.
    """
    doc = _run(lambda: _load(root, theme, strict))
    _run(lambda: doc.serve(force=force))


@app.command(hidden=True)
def post_build(strict: StrictOption = False, root: RootOption = None) -> None:
    """
    Finish the HTML output of a built site (the rustdoc pages of Cargo
    projects). Run by `serve` after each rebuild: `build` does it itself.
    """
    doc = _run(lambda: _load(root, strict=strict))
    if status := _run(lambda: doc.adapter.post_build(doc.build_dir)):
        raise typer.Exit(status)


def main() -> None:
    """
    Start the main CLI application for the doc0 package.
    """
    logging.basicConfig(format="doc0: %(levelname)s: %(message)s", level=logging.WARNING)
    app()
