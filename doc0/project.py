"""
What doc0 needs to know about a project, independent of its language.

Internal module: not re-exported from ``doc0``. ``Doc0`` talks to a project
only through a ``LanguageAdapter``: the adapter reads the language's
manifest (``pyproject.toml``, ``Cargo.toml``) and produces the neutral data below.
See ``dev/rfc/suporte-a-outras-linguagens-arquitetura-comum.md``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Protocol

from .tree import DocFile

__all__ = [
    "Author",
    "NavLink",
    "ProjectMetadata",
    "ProjectConfig",
    "ReadTheDocs",
    "ApiDocs",
    "Watch",
    "LanguageAdapter",
]


class Author(NamedTuple):
    """
    A project author. Either field may be missing.
    """

    name: str | None
    email: str | None


class NavLink(NamedTuple):
    """
    A link in the navigation of the doc0 theme.
    """

    label: str

    #: Relative to the root of the HTML output (e.g. ``api/rust/crate/index.html``).
    href: str


@dataclass(frozen=True)
class ProjectMetadata:
    """
    The project facts the generated site shows, read from its manifest.
    """

    #: The project root, where the manifest is.
    root: Path

    #: Project name, if the manifest declares a valid one.
    name: str | None = None

    #: Static version, if any. A dynamic version is None.
    version: str | None = None

    authors: tuple[Author, ...] = ()

    #: The Markdown README the manifest declares, if any. ``README.md`` at
    #: the root is the fallback, whatever the language.
    readme: Path | None = None

    #: ``(label, url)`` pairs, in manifest order.
    links: tuple[tuple[str, str], ...] = ()

    #: Whether a project without a static version has one at build time, from
    #: the installed distribution (the doc0 theme's ``conf.py`` reads it).
    read_installed_version: bool = False


@dataclass(frozen=True)
class ProjectConfig:
    """
    The raw doc0 configuration table of a project and where it lives.
    """

    values: Mapping[str, object]

    #: The table, as the user writes it (e.g. ``[tool.doc-zero]``).
    table: str

    #: The manifest file name (e.g. ``pyproject.toml``).
    file: str

    def describe(self, key: str) -> str:
        """
        Where ``key`` is set, for error messages.
        """
        return f"{self.table} {key} in {self.file}"


@dataclass
class ReadTheDocs:
    """
    What a project adds to the generated ``.readthedocs.yml``.
    """

    #: Extra ``build.tools`` (e.g. ``{"rust": "latest"}``).
    tools: dict[str, str] = field(default_factory=dict)

    #: Whether the build installs the project (``pip install .``).
    install_project: bool = True

    #: Extra commands, run after ``pip install`` and before
    #: ``python -P -m doc0 build`` (e.g. ``npm ci``).
    commands: list[str] = field(default_factory=list)


@dataclass
class ApiDocs:
    """
    The API reference of a project, as Sphinx sources and settings.
    """

    #: Generated files, by absolute path (e.g. ``docs/api/*.rst``).
    files: dict[Path, DocFile] = field(default_factory=dict)

    #: Directories whose stale generated files are deleted, with the legacy
    #: signatures of their files (see ``doc0.tree.DocTree``).
    owned_dirs: dict[Path, tuple[str, ...]] = field(default_factory=dict)

    #: Names of the API pages under ``api/``, in navigation order, that are
    #: Sphinx documents ``api/<name>``. The doc0 theme lists them.
    modules: list[str] = field(default_factory=list)

    #: API pages that are not Sphinx documents (e.g. rustdoc output), listed
    #: by the doc0 theme after ``modules``.
    external: list[NavLink] = field(default_factory=list)

    #: The Sphinx document the index toctree links to, if the project has an
    #: API reference (e.g. ``api/_index``).
    entry: str | None = None

    #: Directories put first on ``sys.path`` by conf.py, relative to it.
    sys_path: list[str] = field(default_factory=list)

    #: Title of the API group in the doc0 theme navigation.
    nav_title: str = "Modules"

    #: What the API adds to the Read the Docs configuration.
    rtd: ReadTheDocs = field(default_factory=ReadTheDocs)


class Watch(NamedTuple):
    """
    What ``doc0 serve`` watches, besides the docs folder.
    """

    paths: list[Path]

    #: Regular expression of paths to ignore.
    ignore: str

    #: Whether ``doc0 serve`` runs ``post_build`` after each Sphinx rebuild.
    post_build: bool = False


class LanguageAdapter(Protocol):
    """
    Everything ``Doc0`` needs from a project in a given language.
    """

    @property
    def root(self) -> Path: ...

    def config(self) -> ProjectConfig:
        """
        The doc0 configuration table. Cheap and never raises: called by
        ``Doc0.load``, even when the CLI already chose every option.
        """
        ...

    def metadata(self) -> ProjectMetadata:
        """
        The project metadata. Called by ``Doc0.generate``.
        """
        ...

    def api(self, doc_root: Path, *, theme: str, strict: bool) -> ApiDocs:
        """
        The API reference. May import or run the project's code.
        """
        ...

    def watch(self) -> Watch:
        """
        The source paths ``doc0 serve`` watches.
        """
        ...

    def test(self, *, strict: bool) -> int:
        """
        Run the documentation tests. Returns 0 if all passed, else 1.
        """
        ...

    def post_build(self, build_dir: Path) -> int:
        """
        Called by ``Doc0.build`` after Sphinx succeeded, with the HTML output
        directory. Returns 0 on success: any other status is the status of
        the build.
        """
        ...

