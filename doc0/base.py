from __future__ import annotations

import doctest
import inspect
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from importlib.metadata import version as module_version
from logging import getLogger
from pathlib import Path
from typing import Any, Iterable, Iterator, TypedDict

from .errors import Doc0Error
from .exports import parse_export_sections, parse_reexport_sections
from .module import Module, ModuleSpec, find_public_modules
from .pyproject import PyProject
from .readme import readme_body
from .theme import DOC0_THEME, resolve_theme
from .tree import GENERATED_MARKER, DocFile, DocTree, WritePolicy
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
GENERATED_NOTICE = f"{GENERATED_MARKER}: do not edit, changes are overwritten."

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
    python: "3.13"{rust}
  # doc0 generates the Sphinx project and builds it: Read the Docs only
  # hosts the result. Installing the project lets doc0 import it.
  commands:
    - python -m pip install -r {docs}/requirements.txt .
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
_LEGACY_API = (
    r"(?P<name>[\w.]+)\n=+\n\n\.\. automodule:: (?P=name)\n",
    r"Modules\n=======\n\n\.\. toctree::\n   :maxdepth: 2\n   :caption: Contents:\n",
)


@dataclass
class Doc0:
    """
    The root type representing the documentation of your project.
    """

    #: The pyproject.toml file for the project.
    pyproject: PyProject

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

        Raises ``Doc0Error`` if the project has no pyproject.toml.
        """
        root = root or Path.cwd()
        if not (root / "pyproject.toml").is_file():
            raise Doc0Error(f"No pyproject.toml found in {root}: is this a Python project root?")
        pyproject = PyProject(root=root)
        resolved_theme = resolve_theme(theme, pyproject)

        return Doc0(
            doc_root=root / docs,
            pyproject=pyproject,
            theme=resolved_theme,
            strict=strict,
        )

    @property
    def root(self) -> Path:
        """
        The root of the project.
        """
        return self.pyproject.root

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
        pyproject = self.pyproject
        root = self.root
        doc_root = self.doc_root

        roots = pyproject.find_root_modules()
        public_modules = find_public_modules(roots, strict=self.strict)

        conf = Conf.from_pyproject(pyproject, theme=self.theme, license_text=_read_license(root))
        conf.sys_path = _sys_path_entries(roots, doc_root)
        conf.modules = [module.name for module in public_modules]
        index = Index(
            name=pyproject.name,
            tutorials=_select_diataxis_entry(doc_root, "tutorial"),
            how_to_guides=_select_diataxis_entry(doc_root, "how-to-guide"),
            user_guides=_select_diataxis_entry(doc_root, "user-guide"),
            explanations=_select_diataxis_entry(doc_root, "explanation"),
            concepts=_select_diataxis_entry(doc_root, "concept"),
            api_modules=[module.name for module in public_modules],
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
                f"<!-- {GENERATED_NOTICE} -->\n\n{_readme_content(pyproject)}",
                legacy_signature="",
            ),
            doc_root / "api" / "_index.rst": DocFile(
                rst_notice + render_modules_index(public_modules) + "\n"
            ),
        }
        for module in public_modules:
            files[doc_root / "api" / f"{module.name}.rst"] = DocFile(
                rst_notice + module.render(summary=self.theme == DOC0_THEME) + "\n"
            )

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
                rust='\n    rust: "latest"' if any(spec.extension for spec in roots) else "",
            ),
            policy=WritePolicy.IF_MISSING,
            alternatives=(root / ".readthedocs.yaml",),
        )

        return DocTree(
            files=files,
            dirs=[doc_root / "_static"],
            owned_dirs={doc_root / "api": _LEGACY_API},
        )

    def build(self, *, force: bool = False) -> int:
        """
        Build the documentation using sphinx.

        Returns Sphinx's exit status: 0 on success. In strict mode, Sphinx
        warnings are errors.
        """
        from sphinx.cmd.build import main

        self.init(force=force)
        args = [str(self.doc_root), str(self.build_dir)]
        if self.strict:
            args += ["-W", "--keep-going"]
        return main(args)

    def serve(self, *, force: bool = False) -> None:
        """
        Start the live server.

        Besides the docs folder, it watches the project's source modules
        and regenerates the API pages (``doc0 init``) before each rebuild.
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
        for spec in self.pyproject.find_root_modules():
            args += ["--watch", str(spec.path)]
        # The pre-build command writes the API pages: watching them would
        # rebuild twice for each source change.
        args += ["--ignore", str(self.doc_root / "api")]
        args += ["--re-ignore", r"__pycache__|\.pyc$"]
        args += ["--pre-build", shlex.join(init_command)]
        main(args)

    def test(self) -> int:
        """
        Run the doctests of every documented module, including those of
        objects a module documents but defines elsewhere in the project
        (e.g. re-exports from a private module). Objects re-exported from
        other packages are not tested.

        Failures are printed. Returns 0 if every doctest passed, 1
        otherwise.
        """
        finder = doctest.DocTestFinder()
        runner = doctest.DocTestRunner(optionflags=doctest.ELLIPSIS)
        seen: set[tuple[str | None, int | None, str | None]] = set()
        roots = self.pyproject.find_root_modules()
        project = {spec.name for spec in roots}

        for module in find_public_modules(roots, strict=self.strict):
            for test in _module_doctests(finder, module, project):
                key = (test.filename, test.lineno, test.docstring)
                if test.examples and key not in seen:
                    seen.add(key)
                    runner.run(test)

        results = runner.summarize(verbose=False)
        if not results.attempted:
            print("doc0: no doctests found")
        else:
            passed = results.attempted - results.failed
            print(f"doc0: {passed} doctests passed, {results.failed} failed")
        return 1 if results.failed else 0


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
    api_modules: list[str] = field(default_factory=list)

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
        if self.api_modules:
            yield "   api/_index"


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

    @staticmethod
    def from_pyproject(
        pyproject: PyProject,
        /,
        *,
        theme: str,
        license_text: str | None = None,
    ) -> Conf:
        """
        Create a Conf object from a PyProject object and (optionally) the
        text of the project's LICENSE file.

        The first pyproject author's name/email are used, if any. The year
        and, absent a pyproject author name, the author name are taken from
        the LICENSE's copyright notice, if one can be found. A LICENSE
        without a recognizable copyright notice is not an error: the year is
        simply omitted and the author falls back to "unknown author" at
        render time.
        """
        author: str | None = None
        email: str | None = None
        year: int | None = None

        # Extract author information from the pyproject.toml file. PEP 621
        # allows authors with only a name or only an email.
        try:
            author_data = pyproject.authors[0]
            author = author_data.get("name")
            email = author_data.get("email")
        except (TypeError, IndexError, AttributeError):  # no authors, or invalid data
            pass

        # Read the year (and, absent a pyproject author, the author) from
        # the Copyright notice in the LICENSE file.
        if license_text is not None:
            try:
                copyright = find_copyright(license_text)
                year = copyright["year"]
                if author is None:
                    author = copyright["author"]
            except ValueError:
                pass

        release = pyproject.get("project.version")
        urls = pyproject.get("project.urls")
        links = (
            [(label, url) for label, url in urls.items() if isinstance(url, str)]
            if isinstance(urls, dict)
            else []
        )
        return Conf(
            project=pyproject.name,
            author=author,
            email=email,
            year=year,
            release=release if isinstance(release, str) else None,
            theme=theme,
            links=links,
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
        if not self.release and self.project:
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


def render_modules_index(modules: Iterable[Module]) -> str:
    """
    Render the index.rst file for the API documentation.
    """
    lines = [
        "Modules",
        "=======",
        "",
        ".. toctree::",
        "   :maxdepth: 2",
        "   :caption: Contents:",
        "",
    ]
    for module in modules:
        lines.append(f"   {module.name}")
    return "\n".join(lines)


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


def _sys_path_entries(roots: Iterable[ModuleSpec], doc_root: Path) -> list[str]:
    """
    The import roots of the root modules, relative to ``doc_root`` and in
    POSIX form, without duplicates. Modules with a compiled extension are
    left out: they are imported from the installed environment.
    """
    entries = (
        Path(os.path.relpath(spec.import_root, doc_root)).as_posix()
        for spec in roots
        if spec.extension is None
    )
    return list(dict.fromkeys(entries))


def _module_doctests(
    finder: doctest.DocTestFinder, module: Module, project: set[str]
) -> list[doctest.DocTest]:
    """
    The doctests of ``module`` and of the classes and functions its page
    documents that are defined in other modules of the project, whose
    top-level packages are ``project``.
    """
    tests = finder.find(module.module, module.name)
    sections = parse_export_sections(module.source_path, module.module)
    if sections is None:
        sections = parse_reexport_sections(module.source_path, module.module)
    for section in sections or []:
        for name in section.names:
            obj = getattr(module.module, name, None)
            if not (inspect.isclass(obj) or inspect.isroutine(obj)):
                continue
            home = inspect.getmodule(obj)
            if home is None or home is module.module:
                continue
            if home.__name__.partition(".")[0] in project:
                tests += finder.find(obj, f"{module.name}.{name}", module=home)
    return tests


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


def _readme_content(pyproject: PyProject) -> str:
    """
    Compute the content of ``_readme.md`` from the project's README.

    The README is the Markdown file in pyproject's ``readme`` field (a path
    or a table with a ``file`` key), else ``README.md``. If there is none,
    a placeholder mentioning the project name is used. Otherwise, see
    ``readme_body`` for what is kept.
    """
    root = pyproject.root
    field_value = pyproject.get("project.readme")
    if isinstance(field_value, dict):
        field_value = field_value.get("file")
    candidates = [root / "README.md"]
    if isinstance(field_value, str) and field_value.lower().endswith(".md"):
        candidates.insert(0, root / field_value)

    readme_path = first_existing(candidates)
    if readme_path is None:
        return README_PLACEHOLDER.format(name=pyproject.name)
    return readme_body(readme_path.read_text())
