from __future__ import annotations

import re
import shlex
import sys
from dataclasses import dataclass, field
from importlib.metadata import version as module_version
from logging import getLogger
from pathlib import Path
from typing import Any, Iterator, TypedDict

from .cargo import CargoAdapter
from .errors import Doc0Error
from .project import LanguageAdapter, NavLink, ProjectMetadata
from .pyproject import PyProject
from .python import PythonAdapter
from .readme import readme_body
from .theme import DOC0_THEME, resolve_theme
from .tree import GENERATED_NOTICE, DocFile, DocTree, WritePolicy
from .typescript import TypeScriptAdapter
from .util import first_existing

log = getLogger(__name__)

type ModuleName = str

NOT_GIVEN: Any = object()
#: Copyright notices of license texts themselves, not of the project.
LICENSE_AUTHORS = ("Free Software Foundation",)
COPYRIGHT_RE = re.compile(
    r"copyright\s+(?:\(c\)\s*|©\s*)?(?P<year>\d{4})(?:\s*[-–,]\s*\d{4})*"
    r"(?:\s*,)?(?:[ \t]+(?P<author>[^\n]+))?",
    re.IGNORECASE,
)
DEFAULT_EXTENSIONS = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
    "sphinx_mdinclude",
]
LICENSE_FILES = ["LICENSE", "LICENSE.txt", "LICENSE.md", "LICENCE", "COPYING"]
README_PLACEHOLDER = (
    "This is the documentation for {name}. "
    "Please include a README.md file in the documentation root directory."
)
#: Files ``doc0 init`` regenerates, ignored by git (see ``docs/.gitignore``).
GITIGNORE_TEMPLATE = f"""\
# {GENERATED_NOTICE}
# Read the Docs regenerates them: see .readthedocs.yml.
/conf.py
/index.rst
/_readme.md
/api/
"""

READTHEDOCS_TEMPLATE = """\
# Read the Docs configuration file
# See https://docs.readthedocs.io/en/stable/config-file/v2.html for details
version: 2

build:
  os: ubuntu-24.04
  tools:
    python: "3.13"{tools}
  # doc0 generates the Sphinx project and builds it: Read the Docs only
  # hosts the result.{import_note}
  commands:
    - python -m pip install -r {docs}/requirements.txt{project}{commands}
    - python -P -m doc0 build
    - mkdir -p $READTHEDOCS_OUTPUT
    - cp -r dist/docs $READTHEDOCS_OUTPUT/html
"""

#: Legacy signatures: the exact layout of files generated before
#: ``GENERATED_MARKER`` existed, so doc0 recognizes them as its own. A
#: hand-written file that merely uses the same directives doesn't match.
_LEGACY_CONF = (
    r"project = .*\ncopyright = .*\nauthor = .*\nextensions = .*\n"
    r"templates_path = .*\nhtml_theme = .*\nhtml_static_path = .*\n"
    r"exclude_patterns = \['_readme\.md', 'requirements\.txt'\]\s*\Z"
)
_LEGACY_INDEX = (
    r"Welcome to the .* documentation!\n=+\n\.\. mdinclude:: _readme\.md\n\n\n"
    r"Table of contents\n-+\n\n\.\. toctree::\n   :maxdepth: 3\n\n(?:   \S+\n?)*\Z"
)


@dataclass
class Doc0:
    """
    The root type representing the documentation of your project.
    """

    #: The project, seen through the adapter of its language.
    adapter: LanguageAdapter

    #: Base location for the documentation assets
    doc_root: Path

    #: The resolved Sphinx theme name to use for the documentation.
    theme: str

    #: Fail on problems that are otherwise warnings: a submodule that fails
    #: to import, and Sphinx warnings.
    strict: bool = False

    @classmethod
    def load(
        cls,
        root: Path | None = None,
        /,
        *,
        theme: str | None = None,
        docs: str = "docs",
        strict: bool = False,
    ) -> Doc0:
        """
        Load project in the given path.

        ``theme`` is the CLI-provided value, if any; the final theme is
        resolved via ``doc0.theme.resolve_theme`` (CLI value, else
        ``[tool.doc-zero] theme`` in pyproject.toml, else the default).

        Raises ``Doc0Error`` if the project has no supported manifest.
        """
        root = root or Path.cwd()
        adapter = detect_adapter(root, strict=strict)
        resolved_theme = resolve_theme(theme, adapter.config())

        return Doc0(
            doc_root=root / docs,
            adapter=adapter,
            theme=resolved_theme,
            strict=strict,
        )

    @property
    def root(self) -> Path:
        """
        The root of the project.
        """
        return self.adapter.root

    @property
    def pyproject(self) -> PyProject:
        """
        The pyproject.toml of a Python project.

        Raises ``Doc0Error`` for projects in other languages.
        """
        if isinstance(self.adapter, PythonAdapter):
            return self.adapter.pyproject
        raise Doc0Error(f"{self.root} is not a Python project")

    @property
    def build_dir(self) -> Path:
        """
        Where the HTML documentation is built.
        """
        return self.root / "dist" / "docs"

    def init(self, *, force: bool = False) -> None:
        """
        Generate the documentation content and write it to disk.

        Raises ``UnmanagedFilesError`` instead of overwriting or deleting
        files doc0 did not generate, unless ``force`` is set.
        """
        self.generate().write(force=force)

    def generate(self) -> DocTree:
        """
        Compute the documentation tree as data, without writing anything to
        disk. It reads the project's inputs (pyproject.toml, README, LICENSE,
        the docs folder) and imports its public modules, which runs their
        top-level code.
        """
        root = self.root
        doc_root = self.doc_root

        api = self.adapter.api(doc_root, theme=self.theme, strict=self.strict)
        metadata = self.adapter.metadata()

        conf = Conf.from_metadata(metadata, theme=self.theme, license_text=_read_license(root))
        conf.sys_path = api.sys_path
        conf.modules = api.modules
        conf.external = list(api.external)
        conf.api_title = api.nav_title
        index = Index(
            # Known quirk, kept on purpose: a project without a name gets
            # "Welcome to the None documentation!".
            name=str(metadata.name),
            tutorials=_select_diataxis_entry(doc_root, "tutorial"),
            how_to_guides=_select_diataxis_entry(doc_root, "how-to-guide"),
            user_guides=_select_diataxis_entry(doc_root, "user-guide"),
            explanations=_select_diataxis_entry(doc_root, "explanation"),
            concepts=_select_diataxis_entry(doc_root, "concept"),
            api_entry=api.entry,
        )

        rst_notice = f".. {GENERATED_NOTICE}\n\n"
        files: dict[Path, DocFile] = {
            doc_root / "conf.py": DocFile(
                f"# {GENERATED_NOTICE}\n{conf.render()}\n", legacy_signature=_LEGACY_CONF
            ),
            doc_root / "index.rst": DocFile(
                rst_notice + index.render() + "\n", legacy_signature=_LEGACY_INDEX
            ),
            doc_root / "_readme.md": DocFile(
                f"<!-- {GENERATED_NOTICE} -->\n\n{_readme_content(metadata)}",
                legacy_signature="",
            ),
            **api.files,
        }

        docs_rel = doc_root.relative_to(root).as_posix()
        files[doc_root / "requirements.txt"] = DocFile(
            f"doc-zero>={module_version('doc-zero')}\n", policy=WritePolicy.IF_MISSING
        )
        if not _sphinx_runs_on_committed_files(root):
            files[doc_root / ".gitignore"] = DocFile(
                GITIGNORE_TEMPLATE, policy=WritePolicy.IF_MISSING
            )
        files[root / ".readthedocs.yml"] = DocFile(
            READTHEDOCS_TEMPLATE.format(
                docs=docs_rel,
                project=" ." if api.rtd.install_project else "",
                import_note=(
                    " Installing the project lets doc0 import it."
                    if api.rtd.install_project
                    else ""
                ),
                commands="".join(f"\n    - {command}" for command in api.rtd.commands),
                tools="".join(f'\n    {tool}: "{version}"' for tool, version in api.rtd.tools.items()),
            ),
            policy=WritePolicy.IF_MISSING,
            alternatives=(root / ".readthedocs.yaml",),
        )

        return DocTree(
            files=files,
            dirs=[doc_root / "_static"],
            owned_dirs=api.owned_dirs,
        )

    def build(self, *, force: bool = False) -> int:
        """
        Build the documentation using sphinx.

        Returns Sphinx's exit status: 0 on success. In strict mode, Sphinx
        warnings are errors. After a successful Sphinx build, the adapter
        finishes the output (``LanguageAdapter.post_build``) and its status
        is returned.
        """
        from sphinx.cmd.build import main

        self.init(force=force)
        args = [str(self.doc_root), str(self.build_dir)]
        if self.strict:
            args += ["-W", "--keep-going"]
        status = main(args)
        return status or self.adapter.post_build(self.build_dir)

    def serve(self, *, force: bool = False) -> None:
        """
        Start the live server.

        Besides the docs folder, it watches the project's source modules
        and regenerates the API pages (``doc0 init``) before each rebuild.
        When the adapter asks for it (Cargo projects), ``doc0 post-build``
        runs after each rebuild. sphinx-autobuild ignores the output
        directory, so the pages it copies there do not trigger another build.
        """
        from sphinx_autobuild.__main__ import main

        self.init(force=force)
        init_command = [
            sys.executable, "-P", "-m", "doc0", "init",
            "--root", str(self.root),
            "--theme", self.theme,
        ]  # fmt: skip
        args = [str(self.doc_root), str(self.build_dir)]
        if self.strict:
            init_command.append("--strict")
            args += ["-W", "--keep-going"]
        watch = self.adapter.watch()
        for path in watch.paths:
            args += ["--watch", str(path)]
        # The pre-build command writes the API pages: watching them would
        # rebuild twice for each source change.
        args += ["--ignore", str(self.doc_root / "api")]
        args += ["--re-ignore", watch.ignore]
        args += ["--pre-build", shlex.join(init_command)]
        if watch.post_build:
            post_build_command = [
                sys.executable, "-P", "-m", "doc0", "post-build",
                "--root", str(self.root),
            ]  # fmt: skip
            if self.strict:
                post_build_command.append("--strict")
            args += ["--post-build", shlex.join(post_build_command)]
        main(args)

    def test(self) -> int:
        """
        Run the project's documentation tests: for Python, the doctests of
        every documented module (see ``PythonAdapter.test``).

        Failures are printed. Returns 0 if every test passed, 1 otherwise.
        """
        return self.adapter.test(strict=self.strict)


@dataclass
class Index:
    """
    Content of the index.rst file.
    """

    name: str

    # It uses the framework described at https://diataxis.fr. Each entry is
    # the Sphinx document name of the section, relative to the docs folder.
    tutorials: str | None = None
    how_to_guides: str | None = None
    explanations: str | None = None
    user_guides: str | None = None

    # Reference is concepts + api documentation
    concepts: str | None = None

    #: Sphinx document of the API reference, if there is one.
    api_entry: str | None = None

    def render(self) -> str:
        """
        Render the index.rst file.
        """
        return "\n".join(self._iter_lines())

    def _iter_lines(self) -> Iterator[str]:
        title = f"Welcome to the {self.name} documentation!"
        yield title
        yield "=" * len(title)
        yield from [
            "",
            ".. mdinclude:: _readme.md",
            "",
            "",
            "Table of contents",
            "-----------------",
            "",
            ".. toctree::",
            "   :maxdepth: 3",
            "",
        ]

        sections = [
            self.tutorials,
            self.how_to_guides,
            self.user_guides,
            self.explanations,
            self.concepts,
        ]
        for docname in sections:
            if docname:
                yield f"   {docname}"
        if self.api_entry:
            yield f"   {self.api_entry}"


@dataclass
class Conf:
    """
    Information to build the conf.py file.
    """

    project: str | None = None
    author: str | None = None
    email: str | None = None
    year: int | None = None
    release: str | None = None
    extensions: list[str] = field(default_factory=DEFAULT_EXTENSIONS.copy)
    theme: str = "default"

    #: Directories put first on ``sys.path`` so autodoc imports the project
    #: from its source tree, relative to the folder holding conf.py.
    sys_path: list[str] = field(default_factory=list)

    #: Dotted names of the public modules, in documentation order. Only the
    #: doc0 theme uses them, for its navigation.
    modules: list[str] = field(default_factory=list)

    #: ``(label, url)`` pairs from ``[project.urls]``, for the doc0 theme.
    links: list[tuple[str, str]] = field(default_factory=list)

    #: API pages outside Sphinx (rustdoc), for the doc0 theme navigation.
    external: list[NavLink] = field(default_factory=list)

    #: Title of the API group in the doc0 theme navigation.
    api_title: str = "Modules"

    #: Whether the doc0 theme reads a missing version from the installed
    #: distribution.
    read_installed_version: bool = False

    @staticmethod
    def from_metadata(
        metadata: ProjectMetadata,
        /,
        *,
        theme: str,
        license_text: str | None = None,
    ) -> Conf:
        """
        Create a Conf object from the project metadata and (optionally) the
        text of the project's LICENSE file.

        The first author's name/email are used, if any. The year and, absent
        an author name, the author name are taken from the LICENSE's
        copyright notice, if one can be found. A LICENSE without a
        recognizable copyright notice is not an error: the year is simply
        omitted and the author falls back to "unknown author" at render time.
        """
        author, email = metadata.authors[0] if metadata.authors else (None, None)
        year: int | None = None

        # Read the year (and, absent an author, the author) from the
        # Copyright notice in the LICENSE file.
        if license_text is not None:
            try:
                copyright = find_copyright(license_text)
                year = copyright["year"]
                if author is None:
                    author = copyright["author"]
            except ValueError:
                pass

        return Conf(
            project=metadata.name,
            author=author,
            email=email,
            year=year,
            release=metadata.version,
            theme=theme,
            links=list(metadata.links),
            read_installed_version=metadata.read_installed_version,
        )

    def render(self) -> str:
        return "\n".join(self._iter_lines())

    def _iter_lines(self) -> Iterator[str]:
        copyright = f"{self.year}, " if self.year else ""
        copyright += self.author or "unknown author"
        author = self.author or "unknown author"
        if self.email:
            author += f" <{self.email}>"

        if self.sys_path:
            yield "import os"
            yield "import sys"
            yield ""
            yield "# Import the project from its source tree, even when it is not installed."
            yield "sys.path[:0] = ["
            yield "    os.path.abspath(os.path.join(os.path.dirname(__file__), path))"
            yield f"    for path in {self.sys_path!r}"
            yield "]"
            yield ""
        yield f"project = {self.project or 'unnamed project'!r}"
        yield f"copyright = {copyright!r}"
        yield f"author = {author!r}"
        if self.release:
            yield f"release = {self.release!r}"
            yield f"version = {self.release!r}"
        yield f"extensions = {self.extensions!r}"
        yield "templates_path = ['_templates']"
        yield f"html_theme = {self.theme!r}"
        yield "html_static_path = ['_static']"
        yield "exclude_patterns = ['_readme.md', 'requirements.txt']"
        if self.theme == DOC0_THEME:
            yield from self._iter_doc0_theme_lines()

    def _iter_doc0_theme_lines(self) -> Iterator[str]:
        """
        What only doc0 knows and the doc0 theme needs (see
        ``doc0._sphinx_theme``), plus the autodoc settings its look relies on.
        """
        if self.read_installed_version and not self.release and self.project:
            yield ""
            yield "# Dynamic version: read it from the installed distribution."
            yield "from importlib.metadata import PackageNotFoundError, version as _version"
            yield "try:"
            yield f"    release = version = _version({self.project!r})"
            yield "except PackageNotFoundError:"
            yield "    pass"
        yield ""
        yield "html_context = {"
        yield f"    'doc0_modules': {self.modules!r},"
        yield f"    'doc0_links': {[list(link) for link in self.links]!r},"
        if self.api_title != "Modules":
            yield f"    'doc0_api_title': {self.api_title!r},"
        if self.external:
            yield f"    'doc0_external': {[list(link) for link in self.external]!r},"
        yield "}"
        yield "# The module is already in the page title and the navigation."
        yield "add_module_names = False"
        yield "# \"On this page\" lists members by their own name."
        yield "toc_object_entries_show_parents = 'hide'"
        yield "# Long signatures get one parameter per line."
        yield "python_maximum_signature_line_length = 88"
        yield "pygments_style = 'doc0._sphinx_theme.styles.Doc0Light'"
        yield "pygments_dark_style = 'doc0._sphinx_theme.styles.Doc0Dark'"


class Copyright(TypedDict):
    year: int
    author: str | None


def find_copyright(src: str) -> Copyright:
    """
    Find the copyright notice in the given source code.

    Accepts ``(c)``, ``(C)`` or ``©`` after the word, and year ranges or
    lists (``2019-2024``, ``2019, 2021``): the first year is returned.
    Notices of the license text itself (e.g. the FSF's in the GPL) are
    skipped.
    """
    for match in COPYRIGHT_RE.finditer(src):
        author = match.group("author")
        if author and any(name in author for name in LICENSE_AUTHORS):
            continue
        return {
            "year": int(match.group("year")),
            "author": author.strip() if author else None,
        }
    raise ValueError("Copyright notice not found")


def _select_diataxis_entry(doc_root: Path, name: str, plural: str | None = None) -> str | None:
    """
    Return the Sphinx document name of the first existing diataxis entry
    for ``name`` under ``doc_root``: the plural directory (through its
    ``index`` page), then ``<name>.rst``, then ``<name>.md``.

    A directory without an ``index.rst`` or ``index.md`` can't be linked
    from the table of contents: it is skipped with a warning.
    """
    plural = plural or f"{name}s"
    directory = doc_root / plural
    if directory.is_dir():
        if first_existing([directory / "index.rst", directory / "index.md"]):
            return f"{plural}/index"
        log.warning("Skipping %s: add an index.rst or index.md to link it", directory)

    page = first_existing([doc_root / f"{name}.rst", doc_root / f"{name}.md"])
    return page.stem if page else None


def _sphinx_runs_on_committed_files(root: Path) -> bool:
    """
    True if the project's Read the Docs config runs Sphinx itself (e.g. the
    template of doc0 0.2 and older), which needs the generated files
    committed: doc0 then doesn't git-ignore them.
    """
    config = first_existing([root / ".readthedocs.yml", root / ".readthedocs.yaml"])
    if config is None or "doc0 build" in config.read_text():
        return False
    log.warning(
        "%s runs Sphinx on the committed docs, so the generated files are not "
        "git-ignored. Delete it and run doc0 again to get a config that runs doc0.",
        config.name,
    )
    return True


def _read_license(root: Path) -> str | None:
    """
    Return the text of the project's license file (``LICENSE``,
    ``LICENSE.txt``, ``LICENSE.md``, ``LICENCE`` or ``COPYING``), or None
    if there is none.
    """
    license_path = first_existing(root / name for name in LICENSE_FILES)
    return license_path.read_text() if license_path else None


def detect_adapter(root: Path, *, strict: bool = False) -> LanguageAdapter:
    """
    The language adapter for the project at ``root``, from its manifest.

    ``pyproject.toml`` comes first, so a maturin project (which also has a
    ``Cargo.toml``) is a Python project. Without it, a ``Cargo.toml`` with a
    ``[package]`` or ``[workspace]`` table is a Rust project.

    ``strict`` is the setting of ``Doc0.load``, for the adapters whose
    ``post_build`` needs it (TypeScript: TypeDoc warnings are errors).

    Raises ``Doc0Error`` if no supported manifest is found.
    """
    if (root / "pyproject.toml").is_file():
        return PythonAdapter.from_root(root)
    if CargoAdapter.accepts(root):
        return CargoAdapter(root)
    if TypeScriptAdapter.accepts(root):
        return TypeScriptAdapter(root, strict=strict)
    raise Doc0Error(
        f"No supported project found in {root}: expected a pyproject.toml, "
        "a Cargo.toml with a [package] or [workspace] table, "
        "or a package.json with a tsconfig.json or a types field"
    )


def _readme_content(metadata: ProjectMetadata) -> str:
    """
    Compute the content of ``_readme.md`` from the project's README.

    The README is the Markdown file the manifest declares (for Python, the
    ``readme`` field of pyproject.toml), else ``README.md``. If there is
    none, a placeholder mentioning the project name is used. Otherwise, see
    ``readme_body`` for what is kept.
    """
    candidates = [metadata.root / "README.md"]
    if metadata.readme is not None:
        candidates.insert(0, metadata.readme)

    readme_path = first_existing(candidates)
    if readme_path is None:
        # Same quirk as the index title: no name gives "None".
        return README_PLACEHOLDER.format(name=metadata.name)
    return readme_body(readme_path.read_text())
