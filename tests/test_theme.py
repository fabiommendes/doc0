"""
Scenario tests for the ``doc0`` Sphinx theme (phase 1 of the theme RFC).

The theme is opt-in: ``--theme doc0`` or ``[tool.doc-zero] theme = "doc0"``.
These tests cover the name resolution, the data the generated ``conf.py``
hands to the theme, the summary table of the API pages, and real Sphinx
builds of the ``showcase`` corpus project, asserted on the HTML.

Anything that installs a wheel is marked ``slow``. The behaviour that
needs a browser (filter, drawer, scroll highlight, folded values) is
checked by hand with screenshots, not here.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import zipfile
from html.parser import HTMLParser
from pathlib import Path

import pytest
from conftest import make_module_file, make_package, make_pyproject_toml, write

from doc0 import Doc0, ModuleSpec
from test_corpus import CORPUS, DOC0_ROOT, run

# ---------------------------------------------------------------------------
# Theme name
# ---------------------------------------------------------------------------


def test_theme_doc0_is_accepted_from_the_cli_value(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)

    assert Doc0.load(tmp_path, theme="doc0").theme == "doc0"


def test_theme_doc0_is_accepted_from_pyproject(tmp_path):
    make_pyproject_toml(
        tmp_path, name="acme", build_backend=None, extra_toml='\n[tool.doc-zero]\ntheme = "doc0"\n'
    )

    assert Doc0.load(tmp_path).theme == "doc0"


def test_default_theme_is_still_alabaster(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)

    assert Doc0.load(tmp_path).theme == "alabaster"
    assert Doc0.load(tmp_path, theme="default").theme == "alabaster"


# ---------------------------------------------------------------------------
# Generated conf.py
# ---------------------------------------------------------------------------


def acme_project(tmp_path: Path, *, extra_toml: str = "", version: str = "0.1.0") -> Path:
    make_pyproject_toml(
        tmp_path, name="acme", version=version, module_name="acme", extra_toml=extra_toml
    )
    pkg = make_package(tmp_path / "acme", all_=[])
    make_module_file(pkg / "zeta.py", docstring="Zeta.", all_=[])
    make_module_file(pkg / "alpha.py", docstring="Alpha.", all_=[])
    return tmp_path


def conf_namespace(tmp_path: Path, theme: str | None) -> tuple[str, dict[str, object]]:
    doc = Doc0.load(tmp_path, theme=theme)
    content = doc.generate().files[doc.doc_root / "conf.py"].content
    namespace: dict[str, object] = {"__file__": str(doc.doc_root / "conf.py")}
    exec(content, namespace)
    return content, namespace


def test_conf_for_doc0_theme_carries_what_the_navigation_needs(tmp_path):
    acme_project(
        tmp_path,
        extra_toml='\n[project.urls]\nHomepage = "https://example.com"\nSource = "https://example.com/src"\n',
    )

    _, conf = conf_namespace(tmp_path, "doc0")

    assert conf["html_theme"] == "doc0"
    assert conf["html_context"] == {
        # find_public_modules order: roots, then submodules sorted by name.
        "doc0_modules": ["acme", "acme.alpha", "acme.zeta"],
        "doc0_links": [["Homepage", "https://example.com"], ["Source", "https://example.com/src"]],
    }


def test_conf_for_doc0_theme_sets_the_autodoc_and_highlighting_options(tmp_path):
    acme_project(tmp_path)

    _, conf = conf_namespace(tmp_path, "doc0")

    assert conf["add_module_names"] is False
    assert conf["python_maximum_signature_line_length"] == 88
    assert conf["toc_object_entries_show_parents"] == "hide"
    assert conf["pygments_style"] == "doc0._sphinx_theme.styles.Doc0Light"
    assert conf["pygments_dark_style"] == "doc0._sphinx_theme.styles.Doc0Dark"


@pytest.mark.parametrize("theme", [None, "rtd", "alabaster"])
def test_conf_for_other_themes_is_free_of_doc0_theme_settings(tmp_path, theme):
    acme_project(tmp_path)

    content, _ = conf_namespace(tmp_path, theme)

    for setting in ("html_context", "add_module_names", "python_maximum", "pygments"):
        assert setting not in content


def test_conf_for_doc0_theme_without_urls_has_no_links(tmp_path):
    acme_project(tmp_path)

    _, conf = conf_namespace(tmp_path, "doc0")

    assert conf["html_context"]["doc0_links"] == []  # type: ignore[index]


def test_conf_for_doc0_theme_reads_a_dynamic_version_from_the_distribution(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", module_name="acme")
    text = (tmp_path / "pyproject.toml").read_text().replace('version = "0.1.0"\n', "")
    (tmp_path / "pyproject.toml").write_text(
        text.replace("[project]", '[project]\ndynamic = ["version"]')
    )
    make_package(tmp_path / "acme", all_=[])

    content, conf = conf_namespace(tmp_path, "doc0")

    assert "_version('acme')" in content
    # Not installed here: the fallback leaves Sphinx's own default.
    assert "release" not in conf


def test_conf_for_doc0_theme_reads_dynamic_version_of_an_installed_distribution(tmp_path):
    # ``pytest`` is installed: any distribution name stands for "installed".
    make_pyproject_toml(tmp_path, name="pytest", module_name="pytest")
    (tmp_path / "pyproject.toml").write_text(
        (tmp_path / "pyproject.toml").read_text().replace('version = "0.1.0"\n', "")
    )
    make_package(tmp_path / "pytest", all_=[])

    _, conf = conf_namespace(tmp_path, "doc0")

    assert re.fullmatch(r"\d+(\.\d+)+.*", str(conf["release"]))
    assert conf["version"] == conf["release"]


# ---------------------------------------------------------------------------
# Summary table
# ---------------------------------------------------------------------------

SUMMARY_SOURCE = '''
"""Gadgets."""

import functools


class Gadget:
    """A gadget. It has more to say, but not in the summary."""


class Undocumented:
    pass


def make():
    """Make a gadget, *really*: with `markup` and a_snake_case.

    More text.
    """


class Holder:
    """Holds things."""

    @property
    def thing(self):
        return 1

    cached = functools.cached_property(lambda self: 1)


prop = Holder.thing
lazy = Holder.cached

#: The answer, as a comment.
ANSWER = 42
NO_DOC = "x"

__all__ = [
    #: Classes
    #:
    #: Intro text.
    "Gadget",
    "Undocumented",
    #: Callables
    "make",
    #: Values
    "ANSWER",
    "NO_DOC",
    "prop",
    "lazy",
]
'''


def summary_rows(rendered: str) -> list[list[str]]:
    """The rows of the list-table lines of ``rendered``: name, kind, text."""
    rows: list[list[str]] = []
    for line in rendered.splitlines():
        if line.startswith("   * - "):
            rows.append([line.removeprefix("   * - ")])
        elif line.startswith("     - "):
            rows[-1].append(line.removeprefix("     - "))
        elif line == "     -":
            rows[-1].append("")
    return rows


def test_summary_has_one_table_per_section_with_name_kind_and_first_sentence(tmp_path):
    path = write(tmp_path / "gadgets.py", SUMMARY_SOURCE)
    module = ModuleSpec(name="gadgets", path=path).load_module()

    lines = module.render(summary=True).splitlines()

    assert lines[:6] == ["gadgets", "=======", "", ".. automodule:: gadgets", "", "Summary"]
    assert [line for line in lines if line.startswith(".. list-table::")] == [
        ".. list-table:: Classes",
        ".. list-table:: Callables",
        ".. list-table:: Values",
    ]
    assert lines.count("   :class: doc0-summary") == 3
    assert summary_rows("\n".join(lines)) == [
        [":py:obj:`~gadgets.Gadget`", "``class``", "A gadget."],
        [":py:obj:`~gadgets.Undocumented`", "``class``", ""],
        [
            ":py:obj:`~gadgets.make`",
            "``function``",
            # Markup other than literals and roles is escaped, not parsed.
            "Make a gadget, \\*really\\*: with \\`markup\\` and a\\_snake\\_case.",
        ],
        [":py:obj:`~gadgets.ANSWER`", "``data``", "The answer, as a comment."],
        [":py:obj:`~gadgets.NO_DOC`", "``data``", ""],
        [":py:obj:`~gadgets.prop`", "``property``", ""],
        [":py:obj:`~gadgets.lazy`", "``property``", ""],
    ]


def test_summary_comes_before_the_sections_and_does_not_change_them(tmp_path):
    path = write(tmp_path / "gadgets.py", SUMMARY_SOURCE)
    module = ModuleSpec(name="gadgets", path=path).load_module()

    without = module.render().splitlines()
    with_summary = module.render(summary=True).splitlines()

    assert with_summary.index("Summary") < with_summary.index("Classes")
    # Dropping the Summary section gives back the plain rendering.
    start = with_summary.index("Summary")
    end = with_summary.index("Classes")
    assert with_summary[:start] + with_summary[end:] == without


def test_summary_of_a_module_without_sections_is_a_single_untitled_table(tmp_path):
    path = make_module_file(
        tmp_path / "plain.py",
        all_=["go"],
        body="def go():\n    '''Go.'''\n",
    )
    module = ModuleSpec(name="plain", path=path).load_module()

    lines = module.render(summary=True).splitlines()

    assert ".. list-table::" in lines
    assert summary_rows("\n".join(lines)) == [[":py:obj:`~plain.go`", "``function``", "Go."]]


def test_summary_is_skipped_by_the_automodule_fallback(tmp_path):
    path = make_module_file(tmp_path / "bare.py", body="def go():\n    '''Go.'''\n")
    module = ModuleSpec(name="bare", path=path).load_module()

    assert module.render(summary=True) == module.render()


def test_summary_is_only_generated_for_the_doc0_theme(tmp_path):
    acme_project(tmp_path)
    make_module_file(
        tmp_path / "acme" / "alpha.py", all_=["go"], body="def go():\n    '''Go.'''\n"
    )

    for theme, expected in [("doc0", True), (None, False), ("rtd", False)]:
        doc = Doc0.load(tmp_path, theme=theme)
        page = doc.generate().files[doc.doc_root / "api" / "acme.alpha.rst"].content
        assert ("Summary\n-------" in page) is expected


# ---------------------------------------------------------------------------
# Real builds
# ---------------------------------------------------------------------------


class Page(HTMLParser):
    """Collects what the assertions need from a built page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.module_items: list[str] = []
        self.outline: list[str] = []
        self.crumbs: list[str] = []
        self.rows: list[list[str]] = []
        self.guides: list[str] = []
        self.body_class = ""
        self._stack: list[str] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._in_crumbs = False
        self._crumb: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        self._stack.append(tag)
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "body":
            self.body_class = a.get("class", "")
        if tag == "li" and "data-module" in a:
            self.module_items.append(a["data-module"])
        if tag == "a" and a.get("href", "").startswith("#") and self._inside("aside"):
            self.outline.append(a["href"])
        if tag == "nav" and a.get("aria-label") == "Breadcrumb":
            self._in_crumbs = True
        if self._in_crumbs and tag == "li":
            self._crumb = []
        if tag == "tr" and self._inside_summary:
            self._row = []
        if tag == "td" and self._row is not None:
            self._cell = []

    @property
    def _inside_summary(self) -> bool:
        return True

    def _inside(self, tag: str) -> bool:
        return tag in self._stack

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._row is not None and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        if tag == "tr" and self._row:
            self.rows.append(self._row)
            self._row = None
        if self._in_crumbs and tag == "li":
            self.crumbs.append("".join(self._crumb).strip())
        if tag == "nav":
            self._in_crumbs = False
        while self._stack and self._stack.pop() != tag:
            pass

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)
        if self._in_crumbs:
            self._crumb.append(data)


@pytest.fixture(scope="module")
def showcase_build(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The ``showcase`` corpus project built with ``--theme doc0``, strictly."""
    project = tmp_path_factory.mktemp("theme") / "showcase"
    shutil.copytree(CORPUS / "showcase", project)
    assert Doc0.load(project, theme="doc0", strict=True).build() == 0
    return project / "dist" / "docs"


def test_build_lists_modules_in_documentation_order_in_the_sidebar(showcase_build):
    page = Page((showcase_build / "api" / "showcase.html").read_text())

    assert page.module_items == ["showcase", "showcase.bare", "showcase.plain"]
    assert "page-api" in page.body_class


def test_build_header_has_project_version_and_module(showcase_build):
    page = Page((showcase_build / "api" / "showcase.plain.html").read_text())

    assert page.crumbs == ["showcase", "v1.2.0", "API", "showcase.plain"]


def test_build_sidebar_has_the_project_links_and_overview(showcase_build):
    html = (showcase_build / "index.html").read_text()

    assert 'href="https://example.com/showcase/changelog">Changelog</a>' in html
    assert ">Overview</a>" in html
    assert "page-prose" in Page(html).body_class
    # The API branch has its own group: it is not repeated under Guides.
    guides = html.split('id="nav-guides"')[1].split("</section>")[0]
    assert "api/" not in guides


def test_build_on_this_page_lists_sections_and_exported_objects(showcase_build):
    page = Page((showcase_build / "api" / "showcase.html").read_text())

    assert page.outline[:3] == ["#", "#summary", "#registry"]
    for anchor in [
        "#showcase.Registry",
        "#showcase.Registry.add",
        "#showcase.Point",
        "#showcase.parse",
        "#showcase.DEFAULT_TEMPLATE",
        "#constants",
    ]:
        assert anchor in page.outline
    # Every entry points at an element of the page.
    for href in page.outline[1:]:
        assert href[1:] in page.ids


def test_build_summary_table_has_a_row_per_export_with_the_right_kind(showcase_build):
    page = Page((showcase_build / "api" / "showcase.html").read_text())

    rows = [(name, kind) for name, kind, *_ in page.rows]
    assert rows == [
        ("Registry", "class"),
        ("Point", "class"),
        ("Shape", "class"),
        ("parse", "function"),
        ("describe", "function"),
        ("connect", "function"),
        ("DEFAULT_TEMPLATE", "data"),
        ("LIMIT", "data"),
    ]
    descriptions = {name: text for name, _, text in page.rows}
    assert descriptions["Point"] == "A point in the plane."
    assert descriptions["DEFAULT_TEMPLATE"] == "The template used when none is given."
    html = (showcase_build / "api" / "showcase.html").read_text()
    # The name links to the entry of the object.
    assert 'href="#showcase.Registry"' in html and 'id="showcase.Registry"' in html


def test_build_summary_of_a_module_without_sections_and_of_the_fallback(showcase_build):
    plain = Page((showcase_build / "api" / "showcase.plain.html").read_text())
    bare = Page((showcase_build / "api" / "showcase.bare.html").read_text())

    assert [name for name, *_ in plain.rows] == ["slugify", "unslugify", "SEPARATOR"]
    assert bare.rows == []
    assert "showcase.bare.helper" in bare.ids


def test_build_keeps_the_signature_markup_the_theme_styles(showcase_build):
    html = (showcase_build / "api" / "showcase.html").read_text()

    # @overload: the signatures are stacked as consecutive dt of one dl, the
    # second one (after the dt that carries the id) for ``bytes``.
    parse = html.split('id="showcase.parse"')[1].split("</dd>")[0]
    assert parse.count("<dt ") == 1
    assert "<dt" in parse.split("</dt>")[1] and "bytes" in parse.split("</dt>")[1]
    # A signature over 88 characters has one parameter per line.
    assert 'id="showcase.Registry.describe_all"' in html
    describe_all = html.split('id="showcase.Registry.describe_all"')[1].split("</dt>")[0]
    assert describe_all.count("<dd><em class=\"sig-param\">") == 4
    # The long value is there in full: the script only folds it.
    assert '<span class="pre">by</span> <span class="pre">showcase</span>' in html
    assert 'class="viewcode-link"' in html
    assert 'class="headerlink"' in html


def test_build_writes_a_filter_index_with_one_entry_per_object(showcase_build):
    script = (showcase_build / "doc0-index.js").read_text()
    assert script.startswith("var DOC0_INDEX = ")
    index = json.loads(script.removeprefix("var DOC0_INDEX = ").removesuffix(";\n"))

    assert list(index) == ["showcase", "showcase.bare", "showcase.plain"]
    assert index["showcase"]["uri"] == "api/showcase.html"
    items = {name: (kind, anchor) for name, kind, anchor in index["showcase"]["items"]}
    assert items["Registry"] == ("class", "showcase.Registry")
    assert items["Registry.add"] == ("method", "showcase.Registry.add")
    assert items["Registry.size"] == ("property", "showcase.Registry.size")
    assert items["Point.x"] == ("attribute", "showcase.Point.x")
    assert items["parse"] == ("function", "showcase.parse")
    assert items["LIMIT"] == ("data", "showcase.LIMIT")
    assert not any(kind == "module" for kind, _ in items.values())
    # Every entry has its anchor in the page it points to.
    for module, entry in index.items():
        ids = Page((showcase_build / entry["uri"]).read_text()).ids
        assert {anchor for _, _, anchor in entry["items"]} <= ids, module


def test_build_ships_fonts_styles_scripts_and_the_dark_highlighting(showcase_build):
    static = showcase_build / "_static"

    for name in ["doc0.css", "doc0.js", "pygments.css", "pygments-dark.css"]:
        assert (static / name).is_file(), name
    assert len(list((static / "fonts").glob("*.woff2"))) == 7
    assert {p.name for p in (static / "fonts").glob("OFL*.txt")} == {
        "OFL.txt",
        "OFL-bricolage-grotesque.txt",
    }
    dark = (static / "pygments-dark.css").read_text()
    assert '[data-theme="dark"] .highlight' in dark
    assert "prefers-color-scheme: dark" in dark
    html = (showcase_build / "index.html").read_text()
    assert "doc0-index.js" in html and "_static/doc0.js" in html


def test_build_finished_hooks_write_nothing_for_a_builder_that_is_not_html(tmp_path):
    """
    The hooks are registered whenever the theme loads, but write files only
    for ``builder.format == "html"`` and when the build did not fail.
    """
    from sphinx.application import Sphinx
    from sphinx.util.docutils import docutils_namespace

    project = tmp_path / "showcase"
    shutil.copytree(CORPUS / "showcase", project)
    Doc0.load(project, theme="doc0").init()
    out = tmp_path / "out"
    with docutils_namespace():
        app = Sphinx(
            str(project / "docs"), str(project / "docs"), str(out), str(tmp_path / "doctrees"),
            "html", status=None, warning=None,
        )

        app.builder.format = "epub"
        app.emit("build-finished", None)
        assert not (out / "doc0-index.js").exists()
        assert not (out / "_static" / "pygments-dark.css").exists()

        app.builder.format = "html"
        app.emit("build-finished", RuntimeError("the build failed"))
        assert not (out / "doc0-index.js").exists()

        app.emit("build-finished", None)
        assert (out / "doc0-index.js").is_file()
        assert (out / "_static" / "pygments-dark.css").is_file()


def test_build_expands_the_current_guide_with_its_toctree_subtree(tmp_path):
    project = tmp_path / "showcase"
    shutil.copytree(CORPUS / "showcase", project)
    docs = project / "docs"
    write(docs / "user-guide.rst", "User guide\n==========\n\nHow to use it.\n")
    write(
        docs / "tutorials" / "index.rst",
        "Tutorials\n=========\n\n.. toctree::\n\n   first\n   second\n",
    )
    write(docs / "tutorials" / "first.rst", "First steps\n===========\n\nHello.\n")
    write(docs / "tutorials" / "second.rst", "Second steps\n============\n\nAgain.\n")

    assert Doc0.load(project, theme="doc0", strict=True).build() == 0

    out = project / "dist" / "docs"
    first = (out / "tutorials" / "first.html").read_text()
    guides = first.split('id="nav-guides"')[1].split("</section>")[0]
    assert "Tutorials" in guides and "User guide" in guides
    assert "Second steps" in guides  # the open section shows its pages
    assert "api/" not in guides
    assert Page(first).crumbs == ["showcase", "v1.2.0", "First steps"]
    # A page of another section keeps the subtree closed.
    other = (out / "user-guide.html").read_text()
    assert "Second steps" not in other.split('id="nav-guides"')[1].split("</section>")[0]


@pytest.mark.slow
def test_wheel_installs_the_theme_and_builds_without_doc0_in_the_process(tmp_path):
    """
    The wheel carries ``theme.toml``, the layout, CSS, JS and fonts, and the
    ``sphinx.html_themes`` entry point finds the theme in a clean
    environment where only the wheel is installed.
    """
    dist = tmp_path / "dist"
    run(["uv", "build", "--wheel", "--out-dir", dist, DOC0_ROOT])
    wheel = next(dist.glob("doc_zero-*.whl"))
    names = set(zipfile.ZipFile(wheel).namelist())
    for name in [
        "theme.toml",
        "layout.html",
        "static/doc0.css",
        "static/doc0.js",
        "static/fonts/OFL.txt",
        "static/fonts/ibm-plex-sans-latin-400-normal.woff2",
    ]:
        assert f"doc0/_sphinx_theme/{name}" in names, name
    # The look of the rustdoc pages of Cargo projects.
    assert {"doc0/_rustdoc/rustdoc.css", "doc0/_rustdoc/back-bar.html"} <= names

    project, venv = tmp_path / "showcase", tmp_path / "venv"
    shutil.copytree(CORPUS / "showcase", project)
    run(["uv", "venv", "-q", "--python", sys.executable, venv])
    run(["uv", "pip", "install", "-q", "--python", venv / "bin" / "python", wheel])
    run([venv / "bin" / "doc0", "init", "--theme", "doc0"], cwd=project)
    out = tmp_path / "html"

    result = run(
        [venv / "bin" / "python", "-m", "sphinx", "-W", "--keep-going", "-q", project / "docs", out],
        cwd=tmp_path,
        check=False,
    )

    assert result.returncode == 0, result.stdout[-3000:]
    assert (out / "doc0-index.js").is_file()
    assert (out / "_static" / "fonts" / "ibm-plex-mono-latin-600-normal.woff2").is_file()
