from __future__ import annotations

import ast
import functools
import importlib.util
import inspect
import re
import sys
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path
from types import ModuleType
from typing import Iterable, Iterator

from .errors import Doc0Error
from .exports import Section, parse_export_sections, parse_reexport_sections

log = getLogger(__name__)


@dataclass(frozen=True)
class ModuleSpec:
    #: The Python module name
    name: str

    #: The path to the module source file. Packages point to a folder, modules to a file.
    path: Path

    #: Dotted name of the compiled extension module (e.g. ``pkg._core``) of a
    #: maturin project, or ``None``. When set, the module is imported from the
    #: installed environment: the source tree is not put on ``sys.path``,
    #: since it lacks the compiled extension.
    extension: str | None = None

    @property
    def is_package(self) -> bool:
        """
        Return True if the module is a package.
        """
        return self.path.is_dir()

    @property
    def source_path(self) -> Path:
        """
        Return the path to the source file for the module.
        """
        if self.is_package:
            return self.path / "__init__.py"
        return self.path

    def __post_init__(self) -> None:
        if not self.path.exists():
            raise ValueError(f"Module path {self.path} does not exist.")

        if self.path.name == "__init__.py":
            super().__setattr__("path", self.path.parent)

        elif not self.path.is_dir() and self.path.suffix != ".py":
            raise ValueError(f"Module path {self.path} is not a Python file.")

    @property
    def import_root(self) -> Path:
        """
        The directory that must be on ``sys.path`` to import this module by
        its dotted name: the one holding its top-level package.
        """
        return self.path.parents[self.name.count(".")]

    def load_module(self) -> Module:
        """
        Load the module from the spec.

        The module is imported normally, by name, with the directory that
        holds its top-level package put first on ``sys.path``. That way it
        is registered in ``sys.modules`` like any other import, so relative
        imports, dataclasses and anything else that looks a module up by
        name work, and Sphinx's autodoc later sees the same module objects.
        A module already in ``sys.modules`` is reused as is.

        A module with an ``extension`` is imported from the installed
        environment instead, without touching ``sys.path``.

        Raises:
            Doc0Error: If the module has an ``extension`` and the import
                fails because the extension, or the whole project, is not
                installed.
        """
        import importlib

        if self.name not in sys.modules:
            import_root = str(self.import_root)
            if self.extension is None and import_root not in sys.path:
                sys.path.insert(0, import_root)
            importlib.invalidate_caches()

        try:
            module = importlib.import_module(self.name)
        except ModuleNotFoundError as exc:
            if self.extension is not None and exc.name in (self.extension, self.name.split(".")[0]):
                msg = (
                    f"Cannot import {exc.name!r}: the compiled extension {self.extension!r} "
                    "is not installed. Install the project first, with `maturin develop`, "
                    "`pip install -e .` or `pip install .`."
                )
                raise Doc0Error(msg) from exc
            raise
        return Module(source_path=self.source_path, name=self.name, module=module)

    def iter_submodules(self, skip_private: bool = False) -> Iterator[ModuleSpec]:
        """
        Iterate over all sub-modules under this package, depth-first, in
        deterministic order (directory entries sorted by name -- not
        ``Path.iterdir()`` order).

        A package directory yields itself, then its contents, before the
        walk moves on to its next sibling. A directory without
        ``__init__.py`` is a namespace package: it is not yielded itself,
        but is still recursed into. Only ``.py`` files are yielded.

        ``__init__.py`` is never yielded as a pseudo-submodule of its own
        package. Entries whose module name segment is not a valid Python
        identifier (e.g. ``static-files/``, ``my-script.py``) are skipped
        and, for directories, not recursed into -- they can't be imported
        by that dotted name. When ``skip_private`` is set, ``_``-prefixed
        files and directories are skipped the same way.
        """
        if not self.is_package:
            return

        for path in sorted(self.path.iterdir(), key=lambda p: p.name):
            if path.name == "__init__.py":
                continue

            stem = path.stem if path.suffix == ".py" else path.name
            if not stem.isidentifier():
                continue

            if skip_private and stem.startswith("_"):
                continue

            if path.is_dir():
                spec = ModuleSpec(
                    name=f"{self.name}.{path.name}", path=path, extension=self.extension
                )
                if (path / "__init__.py").exists():
                    yield spec
                yield from spec.iter_submodules(skip_private=skip_private)

            elif path.suffix == ".py":
                yield ModuleSpec(
                    name=f"{self.name}.{path.stem}", path=path, extension=self.extension
                )


@dataclass
class Module:
    """
    A Python module with its source and objects.
    """

    #: Path to the source file
    source_path: Path

    #: Python name for the module.
    name: str

    #: Loaded python module
    module: ModuleType

    @property
    def docstring(self) -> str | None:
        """
        Return the module docstring.
        """
        return self.module.__doc__

    @property
    def exports(self) -> list[str] | None:
        """
        Return the list of exported symbols from the module.
        """
        exports = getattr(self.module, "__all__", None)
        if exports is None:
            return None
        return list(exports)

    def render(self, *, summary: bool = False) -> str:
        """
        Render the module documentation as reStructuredText.

        If ``__all__`` can be statically parsed into ordered, ``#:``-delimited
        sections (see ``doc0.exports``), members are listed explicitly, in
        declaration order, grouped under their sections. Otherwise, falls
        back to a single ``automodule`` block listing all members in
        whatever order Sphinx's autodoc picks.

        With ``summary``, a "Summary" section follows the module docstring:
        one table per ``#:`` section (a single untitled one if there are no
        sections) listing each export's name (linked to its entry below),
        its kind (``class``, ``function``, ``property`` or ``data``) and the
        first sentence of its docstring. The fallback listing has no summary,
        since its members are not known before Sphinx runs.
        """
        return "\n".join(self._iter_lines(summary))

    def _iter_lines(self, summary: bool) -> Iterator[str]:
        yield self.name
        yield "=" * len(self.name)
        yield ""

        sections = parse_export_sections(self.source_path, self.module)
        if sections is None:
            sections = parse_reexport_sections(self.source_path, self.module)
        if sections is None:
            yield f".. automodule:: {self.name}"
            yield "   :members:"
            return

        yield f".. automodule:: {self.name}"
        yield ""

        if summary:
            yield from self._iter_summary_lines(sections)
        for section in sections:
            yield from self._iter_section_lines(section)

    def _iter_summary_lines(self, sections: list[Section]) -> Iterator[str]:
        yield "Summary"
        yield "-------"
        yield ""
        for section in sections:
            yield f".. list-table:: {section.title or ''}".rstrip()
            yield "   :class: doc0-summary"
            yield "   :widths: auto"
            yield ""
            for name in section.names:
                obj = getattr(self.module, name, None)
                yield f"   * - :py:obj:`~{self.name}.{name}`"
                yield f"     - ``{_kind(obj)}``"
                yield f"     - {self._summary_text(name, obj)}".rstrip()
            yield ""

    def _summary_text(self, name: str, obj: object) -> str:
        """
        The first sentence of the docstring of ``obj``, the export ``name``
        of this module, escaped to be a reST paragraph. Empty if there is no
        docstring. Data has no docstring of its own: it is read from the
        ``#:`` comment above its assignment, like autodoc does.
        """
        if _kind(obj) == "data":
            doc = self._attribute_doc(name)
        else:
            doc = inspect.getdoc(obj) or ""
            # A dataclass without a docstring gets its signature as one.
            if inspect.isclass(obj) and doc.startswith(f"{obj.__name__}("):
                doc = ""
        paragraph = " ".join(doc.strip().split("\n\n")[0].split())
        match = re.match(r"(.+?[.!?])(?:\s|$)", paragraph)
        return _escape_inline(match.group(1) if match else paragraph)

    def _attribute_doc(self, name: str) -> str:
        """
        The ``#:`` comment or the docstring after the assignment of the
        module-level ``name``, or an empty string.
        """
        from sphinx.errors import PycodeError
        from sphinx.pycode import ModuleAnalyzer

        try:
            docs = ModuleAnalyzer.for_module(self.name).find_attr_docs()
        except PycodeError:
            return ""
        return "\n".join(docs.get(("", name), []))

    def _iter_section_lines(self, section: Section) -> Iterator[str]:
        if section.title:
            yield section.title
            yield "-" * len(section.title)
            yield ""

        for line in section.body:
            yield line
        if section.body:
            yield ""

        for name in section.names:
            yield from self._iter_member_lines(name)
            yield ""

    def _iter_member_lines(self, name: str) -> Iterator[str]:
        qualname = f"{self.name}.{name}"
        kind = _kind(getattr(self.module, name, None))

        if kind == "class":
            yield f".. autoclass:: {qualname}"
            yield "   :members:"
            yield "   :member-order: bysource"
        elif kind == "function":
            yield f".. autofunction:: {qualname}"
        else:
            yield f".. autodata:: {qualname}"


def _kind(obj: object) -> str:
    """
    The kind of an exported object, as shown in the summary table.
    """
    if inspect.isclass(obj):
        return "class"
    # Before isroutine: a cached_property is a non-data descriptor.
    if isinstance(obj, (property, functools.cached_property)):
        return "property"
    if inspect.isroutine(obj):
        return "function"
    return "data"


#: Inline literals and roles keep their markup; everything else is plain text.
_INLINE_MARKUP = re.compile(r"(``[^`]+``|:[\w:.+-]+:`[^`]+`)")


def _escape_inline(text: str) -> str:
    """
    Escape ``text`` so reST renders it as written, except for inline
    literals and roles, which a docstring's first sentence may use.
    """
    parts = _INLINE_MARKUP.split(text)
    # The odd parts are the markup captured by the group.
    escaped = [
        part if index % 2 else re.sub(r"([\\*`|_\[\]])", r"\\\1", part)
        for index, part in enumerate(parts)
    ]
    result = "".join(escaped)
    return f"\\{result}" if result[:1] in "-+#>|:(" and result else result


def find_public_modules(roots: Iterable[ModuleSpec], *, strict: bool = False) -> list[Module]:
    """
    Load and return the public modules of a project, in documentation
    order: every root module, in the given order (always included,
    regardless of docstring, never warned about), followed by each root's
    public submodules -- in the given root order, then in
    ``iter_submodules(skip_private=True)`` order.

    Whether a submodule has a docstring is read from its source, before
    importing it: a submodule without one is skipped (logged at DEBUG) and
    never imported. Submodules with no, or an empty, ``__all__`` are still
    included, but logged at WARNING.

    A root module that fails to import is fatal: its exception propagates
    with its original type, with a note attached naming the dotted module
    name and its source path. A submodule that fails to import (or doesn't
    parse) is skipped with a WARNING, unless ``strict`` is set, in which
    case it is fatal too.
    """
    roots = list(roots)
    public_modules = [_load_module(root) for root in roots]

    for root in roots:
        for sub_module in root.iter_submodules(skip_private=True):
            try:
                has_docstring = _has_docstring(sub_module.source_path)
                if not has_docstring:
                    log.debug("Skipping module %s: no docstring", sub_module.name)
                    continue
                mod = _load_module(sub_module)
            except (Exception, SystemExit) as exc:
                # SystemExit: scripts that parse sys.argv at import time.
                if strict:
                    raise
                log.warning(
                    "Skipping module %s: %s: %s", sub_module.name, type(exc).__name__, exc
                )
                continue

            if mod.exports is None:
                if parse_reexport_sections(mod.source_path, mod.module) is None:
                    log.warning("Module %s has no __all__ attribute", sub_module.name)
            elif not mod.exports:
                log.warning("Module %s does not export any symbols", sub_module.name)

            public_modules.append(mod)

    return public_modules


def _has_docstring(source_path: Path) -> bool:
    """
    True if the module at ``source_path`` starts with a docstring, read
    statically. Raises ``SyntaxError`` (with a note) if it doesn't parse.
    """
    try:
        tree = ast.parse(source_path.read_bytes(), filename=str(source_path))
    except SyntaxError as exc:
        exc.add_note(f"doc0: while parsing {source_path}")
        raise
    return ast.get_docstring(tree) is not None


def _load_module(spec: ModuleSpec) -> Module:
    """
    Load ``spec``, attaching a note identifying the dotted module name and
    its source path to any exception raised during import, then
    re-raising it unchanged.
    """
    try:
        return spec.load_module()
    except (Exception, SystemExit) as exc:
        origin: object = spec.source_path
        if spec.extension is not None:
            # Imported from the environment, not from the source tree.
            found = importlib.util.find_spec(spec.name)
            origin = (found and found.origin) or "the installed environment"
        exc.add_note(f"doc0: while importing module {spec.name!r} from {origin}")
        raise
