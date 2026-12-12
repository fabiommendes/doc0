"""
The ``LanguageAdapter`` for Python projects (``pyproject.toml``).

Internal module: not re-exported from ``doc0``.
"""

from __future__ import annotations

import doctest
import inspect
import os
from collections.abc import Iterable
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path

from .exports import parse_export_sections, parse_reexport_sections
from .module import Module, ModuleSpec, find_public_modules
from .project import ApiDocs, Author, ProjectConfig, ProjectMetadata, ReadTheDocs, Watch
from .pyproject import PyProject
from .theme import DOC0_THEME
from .tree import GENERATED_NOTICE, DocFile

__all__ = ["PythonAdapter"]

log = getLogger(__name__)

#: Legacy signatures of the API pages of doc0 0.2 and older (see
#: ``doc0.tree.DocTree.owned_dirs``).
LEGACY_API = (
    r"(?P<name>[\w.]+)\n=+\n\n\.\. automodule:: (?P=name)\n",
    r"Modules\n=======\n\n\.\. toctree::\n   :maxdepth: 2\n   :caption: Contents:\n",
)


@dataclass
class PythonAdapter:
    """
    A Python project: metadata from ``pyproject.toml``, the API reference
    from autodoc, the doctests run by ``doctest``.
    """

    pyproject: PyProject

    @classmethod
    def from_root(cls, root: Path) -> PythonAdapter:
        return cls(PyProject(root=root))

    @property
    def root(self) -> Path:
        return self.pyproject.root

    def config(self) -> ProjectConfig:
        tool = self.pyproject.data.get("tool")
        values = tool.get("doc-zero", {}) if isinstance(tool, dict) else {}
        if not isinstance(values, dict):
            log.warning("Ignoring [tool] doc-zero in pyproject.toml: expected a table")
            values = {}
        return ProjectConfig(values, table="[tool.doc-zero]", file="pyproject.toml")

    def metadata(self) -> ProjectMetadata:
        """
        Metadata from the ``[project]`` table. Invalid optional fields are
        ignored; a ``name`` that isn't a string raises ``TypeError``.
        """
        pyproject = self.pyproject
        # PEP 621 allows authors with only a name or only an email.
        try:
            authors = tuple(
                Author(item.get("name"), item.get("email")) for item in pyproject.authors
            )
        except (TypeError, AttributeError):  # invalid data
            authors = ()

        version = pyproject.get("project.version")
        urls = pyproject.get("project.urls")
        links = (
            tuple((label, url) for label, url in urls.items() if isinstance(url, str))
            if isinstance(urls, dict)
            else ()
        )
        readme = pyproject.get("project.readme")
        if isinstance(readme, dict):
            readme = readme.get("file")
        return ProjectMetadata(
            root=self.root,
            name=pyproject.name,
            version=version if isinstance(version, str) else None,
            authors=authors,
            readme=(
                self.root / readme
                if isinstance(readme, str) and readme.lower().endswith(".md")
                else None
            ),
            links=links,
            read_installed_version=True,
        )

    def api(self, doc_root: Path, *, theme: str, strict: bool) -> ApiDocs:
        """
        One autodoc page per public module, plus the ``api/_index.rst`` that
        lists them. Imports the project's modules.
        """
        roots = self.pyproject.find_root_modules()
        public_modules = find_public_modules(roots, strict=strict)
        rst_notice = f".. {GENERATED_NOTICE}\n\n"
        files = {
            doc_root / "api" / "_index.rst": DocFile(
                rst_notice + render_modules_index(public_modules) + "\n"
            ),
        }
        for module in public_modules:
            files[doc_root / "api" / f"{module.name}.rst"] = DocFile(
                rst_notice + module.render(summary=theme == DOC0_THEME) + "\n"
            )
        return ApiDocs(
            files=files,
            owned_dirs={doc_root / "api": LEGACY_API},
            modules=[module.name for module in public_modules],
            entry="api/_index" if public_modules else None,
            sys_path=_sys_path_entries(roots, doc_root),
            # Installing a project with a compiled extension builds it.
            rtd=ReadTheDocs(tools={"rust": "latest"} if any(spec.extension for spec in roots) else {}),
        )

    def watch(self) -> Watch:
        return Watch(
            paths=[spec.path for spec in self.pyproject.find_root_modules()],
            ignore=r"__pycache__|\.pyc$",
        )

    def post_build(self, build_dir: Path) -> int:
        return 0

    def test(self, *, strict: bool) -> int:
        """
        Run the doctests of every documented module, including those of
        objects a module documents but defines elsewhere in the project
        (e.g. re-exports from a private module). Objects re-exported from
        other packages are not tested.
        """
        finder = doctest.DocTestFinder()
        runner = doctest.DocTestRunner(optionflags=doctest.ELLIPSIS)
        seen: set[tuple[str | None, int | None, str | None]] = set()
        roots = self.pyproject.find_root_modules()
        project = {spec.name for spec in roots}

        for module in find_public_modules(roots, strict=strict):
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
