"""
Scenario tests for doc0's toplevel public entry point: the Doc0 class.

These tests build small fixture projects on disk and drive them entirely
through Doc0's public methods and properties.

Sphinx and sphinx-autobuild are stubbed out via the fake_sphinx fixture
(see conftest.py) since Doc0 only imports them

lazily inside build()/serve() -- this lets the full public flow run without
those (heavy) dependencies installed.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from conftest import make_maturin_scenario, make_module_file, make_package, make_pyproject_toml, write

from doc0 import Doc0
from doc0.errors import Doc0Error, UnmanagedFilesError
from doc0.tree import DocTree, WritePolicy
from tests.conftest import Recorder

# ---------------------------------------------------------------------------
# Doc0.load() / .root
# ---------------------------------------------------------------------------


def test_load_builds_doc_root_under_docs_by_default(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)

    doc = Doc0.load(tmp_path)

    assert doc.doc_root == tmp_path / "docs"
    assert doc.root == tmp_path
    assert doc.theme == "alabaster"


@pytest.mark.parametrize(
    "tool",
    [
        pytest.param("tool = 1\n", id="tool-not-a-table"),
        pytest.param('[tool]\ndoc-zero = "rtd"\n', id="doc-zero-not-a-table"),
    ],
)
def test_load_ignores_a_malformed_doc0_table(tmp_path, caplog, tool):
    """
    A malformed ``[tool]`` never breaks ``load``: the theme falls back to
    the default, and a ``doc-zero`` key that isn't a table is reported.
    """
    write(tmp_path / "pyproject.toml", tool + '[project]\nname = "acme"\n')

    assert Doc0.load(tmp_path).theme == "alabaster"
    assert Doc0.load(tmp_path, theme="rtd").theme == "sphinx_rtd_theme"
    assert ("expected a table" in caplog.text) == ("doc-zero" in tool)


def test_pyproject_is_the_python_projects_manifest(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)

    assert Doc0.load(tmp_path).pyproject.name == "acme"


def test_pyproject_fails_for_a_project_in_another_language(tmp_path):
    """
    ``Doc0`` accepts any language adapter; only Python projects have a
    pyproject.toml. No other adapter exists yet, so a stub stands in.
    """

    class OtherLanguage:
        root = tmp_path

    doc = Doc0(adapter=OtherLanguage(), doc_root=tmp_path / "docs", theme="alabaster")  # type: ignore[arg-type]

    with pytest.raises(Doc0Error, match="not a Python project"):
        doc.pyproject


def test_load_accepts_custom_docs_dir_and_theme(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)

    doc = Doc0.load(tmp_path, theme="sphinx_rtd_theme", docs="site")

    assert doc.doc_root == tmp_path / "site"
    assert doc.theme == "sphinx_rtd_theme"


# (--theme / Doc0.load(theme=...), [tool.doc-zero] theme) -> Sphinx theme.
# A pyproject value of None means the key is absent.
THEME_CASES = [
    pytest.param(None, None, "alabaster", id="default"),
    pytest.param(None, '"rtd"', "sphinx_rtd_theme", id="pyproject-alias-rtd"),
    pytest.param(
        None, '"readthedocs"', "sphinx_rtd_theme", id="pyproject-alias-readthedocs"
    ),
    pytest.param(None, '"default"', "alabaster", id="pyproject-alias-default"),
    pytest.param(None, '"furo"', "furo", id="pyproject-plain-name"),
    pytest.param(
        None, '"sphinx_material.theme"', "sphinx_material.theme", id="dotted-name"
    ),
    pytest.param("rtd", None, "sphinx_rtd_theme", id="cli-alias"),
    pytest.param("sphinx_book_theme", '"rtd"', "sphinx_book_theme", id="cli-wins"),
    pytest.param("default", '"furo"', "alabaster", id="cli-alias-wins"),
    pytest.param("furo", '"bad theme"', "furo", id="unused-pyproject-value-ignored"),
]

THEME_ERROR_CASES = [
    pytest.param("bad theme", None, ["'bad theme'", "--theme"], id="invalid-cli"),
    pytest.param("", '"furo"', ["--theme"], id="empty-cli"),
    pytest.param(
        None, '"bad theme"', ["'bad theme'", "tool.doc-zero"], id="invalid-pyproject"
    ),
    pytest.param(None, "42", ["42", "tool.doc-zero"], id="non-string-pyproject"),
]


def theme_project(root: Path, pyproject_theme: str | None) -> Path:
    extra = ""
    if pyproject_theme is not None:
        extra = f"\n[tool.doc-zero]\ntheme = {pyproject_theme}\n"
    return make_loadable_project(root, name="acme", extra_toml=extra)


@pytest.mark.parametrize(("cli", "pyproject_theme", "expected"), THEME_CASES)
def test_load_resolves_theme(tmp_path, cli, pyproject_theme, expected):
    theme_project(tmp_path, pyproject_theme)

    doc = Doc0.load(tmp_path, theme=cli)

    assert doc.theme == expected
    conf = doc.generate().files[doc.doc_root / "conf.py"].content
    assert f"html_theme = {expected!r}" in conf


@pytest.mark.parametrize(("cli", "pyproject_theme", "fragments"), THEME_ERROR_CASES)
def test_load_rejects_invalid_theme_naming_its_source(
    tmp_path, cli, pyproject_theme, fragments
):
    theme_project(tmp_path, pyproject_theme)

    with pytest.raises(ValueError) as excinfo:
        Doc0.load(tmp_path, theme=cli)

    for fragment in fragments:
        assert fragment in str(excinfo.value)


def test_load_reports_invalid_toml_as_a_doc0_error(tmp_path):
    write(tmp_path / "pyproject.toml", "[project\nname = 1\n")

    with pytest.raises(Doc0Error, match="Invalid TOML"):
        Doc0.load(tmp_path)


def test_load_requires_a_supported_manifest(tmp_path):
    with pytest.raises(Doc0Error, match="No supported project"):
        Doc0.load(tmp_path)


def without_notice(content: str) -> str:
    """Drop the leading "Generated by doc0" paragraph of a generated file."""
    notice, _, rest = content.partition("\n\n")
    assert "Generated by doc0" in notice
    return rest


def test_load_defaults_root_to_cwd(tmp_path, monkeypatch):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    monkeypatch.chdir(tmp_path)

    doc = Doc0.load()

    assert doc.root == tmp_path


# ---------------------------------------------------------------------------
# A minimal, loadable project fixture
# ---------------------------------------------------------------------------


def make_loadable_project(tmp_path, **toml_kwargs):
    """
    A project whose sole root module is a single .py file.

    Goes through the "uv build system" layout with module-name "acme" and
    module-root "" (the project root), resolving to the single-file module
    <root>/acme.py. This shape is kept simple and dependency-free for tests
    that only care about the docs-generation pipeline, not module layout
    detection (which has its own coverage in test_pyproject.py).
    """
    make_pyproject_toml(
        tmp_path,
        build_backend="uv_build",
        module_name="acme",
        **toml_kwargs,
    )
    make_module_file(
        tmp_path / "acme.py",
        docstring="The acme package.",
        all_=["main"],
    )
    return tmp_path


# ---------------------------------------------------------------------------
# generate(): the doc tree as data
# ---------------------------------------------------------------------------


def generate(root: Path, **load_kwargs) -> tuple[Doc0, DocTree]:
    doc = Doc0.load(root, **load_kwargs)
    return doc, doc.generate()


def snapshot(root: Path) -> dict[str, str | None]:
    """Every path under *root*, with file contents (None for directories)."""
    return {
        str(p.relative_to(root)): (p.read_text() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
        if "__pycache__" not in p.parts
    }


def test_generate_writes_nothing_to_disk(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")  # no README.md, no docs/
    before = snapshot(tmp_path)

    Doc0.load(tmp_path).generate()

    assert snapshot(tmp_path) == before


def test_generate_lists_every_file_with_its_write_policy(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc, tree = generate(tmp_path)
    docs = tmp_path / "docs"

    assert {path: f.policy for path, f in tree.files.items()} == {
        docs / "conf.py": WritePolicy.OVERWRITE,
        docs / "index.rst": WritePolicy.OVERWRITE,
        docs / "_readme.md": WritePolicy.OVERWRITE,
        docs / "api" / "acme.rst": WritePolicy.OVERWRITE,
        docs / "api" / "_index.rst": WritePolicy.OVERWRITE,
        docs / "requirements.txt": WritePolicy.IF_MISSING,
        docs / ".gitignore": WritePolicy.IF_MISSING,
        tmp_path / ".readthedocs.yml": WritePolicy.IF_MISSING,
    }
    assert tree.dirs == [docs / "_static"]
    assert list(tree.owned_dirs) == [docs / "api"]


def test_generate_marks_every_owned_file_as_generated(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc, tree = generate(tmp_path)

    for path, file in tree.files.items():
        if file.policy is WritePolicy.OVERWRITE:
            assert "Generated by doc0" in file.content.splitlines()[0], path


def test_generate_requirements_pin_doc_zero(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc, tree = generate(tmp_path)

    assert tree.files[doc.doc_root / "requirements.txt"].content.startswith(
        "doc-zero>="
    )


def test_generate_places_everything_under_a_custom_docs_dir(tmp_path: Path):
    """Regression: requirements.txt used to go to <root>/docs regardless."""
    make_loadable_project(tmp_path, name="acme")
    doc, tree = generate(tmp_path, docs="site")
    site = tmp_path / "site"

    assert site / "requirements.txt" in tree.files
    outside_site = [p for p in tree.files if site not in p.parents]
    assert outside_site == [tmp_path / ".readthedocs.yml"]

    rtd = tree.files[tmp_path / ".readthedocs.yml"].content
    assert "pip install -r site/requirements.txt ." in rtd


def test_a_third_language_adapter_shapes_the_navigation_title_and_readthedocs(tmp_path: Path):
    """
    No real adapter uses ``ApiDocs.rtd.commands`` or a custom ``nav_title``
    yet, so a fake adapter stands in.
    """
    from doc0.project import ApiDocs, ProjectConfig, ProjectMetadata, ReadTheDocs, Watch

    class Fake:
        root = tmp_path

        def config(self) -> ProjectConfig:
            return ProjectConfig(values={}, table="[x]", file="x.toml")

        def metadata(self) -> ProjectMetadata:
            return ProjectMetadata(root=tmp_path, name="acme")

        def api(self, doc_root: Path, *, theme: str, strict: bool) -> ApiDocs:
            return ApiDocs(
                nav_title="Packages",
                rtd=ReadTheDocs(tools={"node": "22"}, commands=["npm ci", "npm run build"]),
            )

        def watch(self) -> Watch:
            return Watch(paths=[], ignore="")

        def test(self, *, strict: bool) -> int:
            return 0

        def post_build(self, build_dir: Path) -> int:
            return 0

    doc = Doc0(adapter=Fake(), doc_root=tmp_path / "docs", theme="doc0")  # type: ignore[arg-type]
    tree = doc.generate()

    conf = tree.files[tmp_path / "docs" / "conf.py"].content
    assert "'doc0_api_title': 'Packages'" in conf
    rtd = tree.files[tmp_path / ".readthedocs.yml"].content
    assert 'node: "22"' in rtd
    assert (
        "requirements.txt .\n    - npm ci\n    - npm run build\n    - python -P -m doc0 build" in rtd
    )


# --- API pages and public-module discovery ---------------------------------


def test_generate_documents_a_package_shaped_root_module(tmp_path):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    make_package(tmp_path / "acme", docstring="The acme package.", all_=["main"])

    doc, tree = generate(tmp_path)

    assert doc.doc_root / "api" / "acme.rst" in tree.files
    index = tree.files[doc.doc_root / "index.rst"].content
    assert "Welcome to the acme documentation!" in index


def test_generate_documents_exactly_the_public_modules_in_order(tmp_path):
    """
    Which modules are public, and in what order, is decided by
    find_public_modules() (see test_module.py); generate() writes one page
    per public module and lists them in that order in api/_index.rst.
    """
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    pkg = make_package(tmp_path / "acme", docstring="The acme package.", all_=["main"])
    for name in ("zeta", "alpha", "mid"):
        make_module_file(pkg / f"{name}.py", docstring=f"{name}.", all_=[])
    make_module_file(pkg / "helpers.py", docstring=None)
    make_module_file(pkg / "_private.py")

    doc, tree = generate(tmp_path)

    expected = ["acme", "acme.alpha", "acme.mid", "acme.zeta"]
    api = doc.doc_root / "api"
    pages = sorted(p.stem for p in tree.files if p.parent == api)
    assert pages == sorted([*expected, "_index"])
    api_index = tree.files[api / "_index.rst"].content
    toctree = [
        line.strip()
        for line in api_index.splitlines()
        if line.startswith("   ") and not line.strip().startswith(":")
    ]
    assert toctree == expected


def test_generate_api_page_and_index_for_single_file_module(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc, tree = generate(tmp_path)

    index = tree.files[doc.doc_root / "index.rst"].content
    assert ".. mdinclude:: _readme.md" in index
    assert "   api/_index" in index

    api_index = tree.files[doc.doc_root / "api" / "_index.rst"].content
    assert "   acme" in api_index

    module_rst = without_notice(tree.files[doc.doc_root / "api" / "acme.rst"].content)
    assert module_rst.splitlines()[:2] == ["acme", "===="]
    assert ".. automodule:: acme" in module_rst


# --- index.rst: diataxis sections ------------------------------------------


@pytest.mark.parametrize(
    ("entry", "toctree_entry"),
    [
        ("tutorials/index.rst", "tutorials/index"),
        ("how-to-guides/index.md", "how-to-guides/index"),
        ("user-guides/index.rst", "user-guides/index"),
        ("explanations/index.rst", "explanations/index"),
        ("concepts/index.md", "concepts/index"),
        ("concept.rst", "concept"),
        ("user-guide.md", "user-guide"),
    ],
)
def test_generate_index_includes_diataxis_section_when_present(
    tmp_path: Path, entry, toctree_entry
):
    make_loadable_project(tmp_path, name="acme")
    write(tmp_path / "docs" / entry, "Content.\n")

    doc, tree = generate(tmp_path)

    index = tree.files[doc.doc_root / "index.rst"].content
    assert f"   {toctree_entry}" in index


def test_generate_index_skips_a_diataxis_directory_without_index(tmp_path: Path, caplog):
    """Regression: the toctree used to point at the directory itself, which
    Sphinx reports as a nonexistent document."""
    make_loadable_project(tmp_path, name="acme")
    write(tmp_path / "docs" / "tutorials" / "first.rst", "First.\n")
    write(tmp_path / "docs" / "tutorial.rst", "Tutorial.\n")

    with caplog.at_level("WARNING"):
        doc, tree = generate(tmp_path)

    index = tree.files[doc.doc_root / "index.rst"].content
    assert "   tutorial\n" in index
    assert "tutorials" not in index
    assert "add an index.rst or index.md" in caplog.text


def test_generate_index_omits_diataxis_sections_when_absent(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc, tree = generate(tmp_path)

    index = tree.files[doc.doc_root / "index.rst"].content
    for entry in ("tutorial", "how-to-guide", "user-guide", "explanation", "concept"):
        assert f"   {entry}" not in index


# --- _readme.md ------------------------------------------------------------


def readme_md(tmp_path: Path, readme: str | None) -> str:
    make_loadable_project(tmp_path, name="acme")
    if readme is not None:
        write(tmp_path / "README.md", readme)
    doc, tree = generate(tmp_path)
    assert tmp_path / "README.md" not in tree.files
    return without_notice(tree.files[doc.doc_root / "_readme.md"].content)


def test_generate_readme_comes_from_the_pyproject_readme_field(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme", extra_toml="")
    pyproject = tmp_path / "pyproject.toml"
    text = pyproject.read_text().replace("[project]\n", '[project]\nreadme = {file = "docs/INTRO.md"}\n')
    pyproject.write_text(text)
    write(tmp_path / "docs" / "INTRO.md", "# Acme\n\nFrom the readme field.\n")
    write(tmp_path / "README.md", "# Acme\n\nFrom README.md.\n")

    doc, tree = generate(tmp_path)

    assert "From the readme field." in tree.files[doc.doc_root / "_readme.md"].content


def test_generate_readme_placeholder_goes_to_docs_not_project_root(tmp_path: Path):
    """Regression: the placeholder used to be written to <root>/README.md."""
    assert "acme" in readme_md(tmp_path, None)


@pytest.mark.parametrize(
    ("readme", "expected"),
    [
        pytest.param(
            "# Acme\n\nAcme does things.\n", "Acme does things.", id="atx-title"
        ),
        pytest.param(
            "Acme\n====\n\nAcme does things.\n",
            "Acme does things.",
            id="setext-title",
        ),
        pytest.param(
            "# Acme\n\nBadges and noise.\n\n<!-- doc0-start -->\n\nAcme does things.\n",
            "\n\nAcme does things.\n",
            id="doc0-start-marker",
        ),
        pytest.param(
            "Just a plain paragraph, no title.\n",
            "Just a plain paragraph, no title.",
            id="no-title",
        ),
        pytest.param("", "", id="empty"),
    ],
)
def test_generate_readme_extracts_body_from_project_readme(
    tmp_path: Path, readme, expected
):
    assert readme_md(tmp_path, readme) == expected


def test_generate_readme_accepts_the_documented_doc_zero_start_marker(tmp_path: Path):
    """The user guide documents ``<!-- doc-zero-start -->``; the code used to
    accept only ``<!-- doc0-start -->``."""
    readme = "# Acme\n\n[![PyPI](https://img.shields.io/pypi/v/acme)](x)\n\n<!-- doc-zero-start -->\nBody.\n"
    assert readme_md(tmp_path, readme) == "\nBody.\n"


def test_generate_readme_marker_keeps_everything_after_it_verbatim(tmp_path: Path):
    """Badges after the marker are the user's explicit choice: keep them."""
    readme = "Noise.\n<!-- doc0-start -->\n![CI](https://img.shields.io/x)\nBody.\n"
    assert readme_md(tmp_path, readme) == "\n![CI](https://img.shields.io/x)\nBody.\n"


@pytest.mark.parametrize(
    ("readme", "expected"),
    [
        pytest.param(
            "Noise.\n<!-- doc-zero-start -->\nBody.\n<!-- doc-zero-end -->\nFooter.\n",
            "\nBody.\n",
            id="start-and-end-markers",
        ),
        pytest.param(
            "Noise.\n<!--doc0-start-->\nBody.\n<!--doc0-end-->\nFooter.\n",
            "\nBody.\n",
            id="legacy-markers-without-spaces",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "![PyPI](https://img.shields.io/pypi/v/acme)\n"
            "\n"
            "Acme does things.\n"
            "<!-- doc-zero-end -->\n"
            "## Contributing\n",
            "Acme does things.",
            id="end-marker-only-applies-default-rules-to-the-rest",
        ),
        pytest.param(
            "<!-- doc-zero-end -->\nNoise.\n<!-- doc-zero-start -->\nBody.\n",
            "\nBody.\n",
            id="end-marker-before-start-marker-is-ignored",
        ),
    ],
)
def test_generate_readme_end_marker_drops_everything_after_it(
    tmp_path: Path, readme, expected
):
    assert readme_md(tmp_path, readme) == expected


@pytest.mark.parametrize(
    ("readme", "expected"),
    [
        pytest.param(
            "# Acme\n"
            "\n"
            "[![PyPI](https://img.shields.io/pypi/v/acme.svg)](https://pypi.org/project/acme)\n"
            "[![Docs](https://readthedocs.org/projects/acme/badge/?version=latest)](https://acme.rtfd.io)\n"
            "[![CI](https://github.com/me/acme/actions/workflows/ci.yml/badge.svg)](https://github.com/me/acme/actions)\n"
            "\n"
            "Acme does things.\n",
            "Acme does things.",
            id="badge-lines-under-title",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "[![Coverage](https://coveralls.io/repos/github/me/acme/badge.svg?branch=main)](https://coveralls.io/x) "
            "![codecov](https://codecov.io/gh/me/acme/graph/badge.svg) "
            "![Downloads](https://static.pepy.tech/badge/acme)\n"
            "\n"
            "Acme does things.\n",
            "Acme does things.",
            id="several-badges-on-one-line",
        ),
        pytest.param(
            "[![PyPI](https://badge.fury.io/py/acme.svg)](https://pypi.org/project/acme)\n"
            "\n"
            "# Acme\n"
            "\n"
            "Acme does things.\n",
            "Acme does things.",
            id="badges-above-title",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "[![PyPI][pypi-badge]][pypi-link]\n"
            "\n"
            "Acme does things. See [the docs][docs].\n"
            "\n"
            "[pypi-badge]: https://img.shields.io/pypi/v/acme\n"
            "[pypi-link]: https://pypi.org/project/acme\n"
            "[docs]: https://acme.rtfd.io\n",
            "Acme does things. See [the docs][docs].\n\n[docs]: https://acme.rtfd.io",
            id="reference-style-badges-and-their-definitions",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            '<a href="https://pypi.org/project/acme"><img src="https://img.shields.io/pypi/v/acme" alt="PyPI"></a>\n'
            '<img src="https://img.shields.io/badge/license-MIT-blue">\n'
            "\n"
            "Acme does things.\n",
            "Acme does things.",
            id="html-badges",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "Acme does things.\n"
            "\n"
            "![Build status](https://img.shields.io/badge/build-passing-green)\n"
            "\n"
            "More text.\n",
            "Acme does things.\n\nMore text.",
            id="badge-line-later-in-document",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "Acme is ![stable](https://img.shields.io/badge/stable-yes-green) software.\n",
            "Acme is ![stable](https://img.shields.io/badge/stable-yes-green) software.",
            id="inline-badge-in-prose-is-kept",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "![Architecture](docs/_static/architecture.png)\n"
            "[![Screenshot](https://example.com/shot.png)](https://example.com)\n",
            "![Architecture](docs/_static/architecture.png)\n"
            "[![Screenshot](https://example.com/shot.png)](https://example.com)",
            id="non-badge-images-are-kept",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            '<img src="docs/logo.png" alt="Acme logo">\n'
            "\n"
            "Acme does things. ![PyPI][pypi]\n"
            "\n"
            "[pypi]: https://img.shields.io/pypi/v/acme\n",
            '<img src="docs/logo.png" alt="Acme logo">\n\nAcme does things. ![PyPI][pypi]\n\n[pypi]: https://img.shields.io/pypi/v/acme',
            id="non-badge-html-image-and-inline-reference-badge-are-kept",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "Acme does things.\n"
            "\n"
            "![PyPI][pypi]\n"
            "\n"
            "[pypi]: https://img.shields.io/pypi/v/acme\n",
            "Acme does things.",
            id="badge-definitions-at-end-of-file",
        ),
        pytest.param(
            "# Acme\n"
            "\n"
            "```markdown\n"
            "![PyPI](https://img.shields.io/pypi/v/acme)\n"
            "```\n",
            "```markdown\n![PyPI](https://img.shields.io/pypi/v/acme)\n```",
            id="badges-inside-code-fences-are-kept",
        ),
    ],
)
def test_generate_readme_strips_known_badges_by_default(
    tmp_path: Path, readme, expected
):
    assert readme_md(tmp_path, readme) == expected


# --- conf.py ---------------------------------------------------------------


def conf_py(tmp_path: Path, license: str | None = None, **toml_kwargs) -> str:
    make_loadable_project(tmp_path, name="acme", **toml_kwargs)
    if license is not None:
        write(tmp_path / "LICENSE", license)
    doc, tree = generate(tmp_path)
    return tree.files[doc.doc_root / "conf.py"].content


def test_conf_uses_first_author_name_and_email_from_pyproject(tmp_path: Path):
    conf = conf_py(
        tmp_path, authors=[{"name": "Ada Lovelace", "email": "ada@example.com"}]
    )
    assert "author = 'Ada Lovelace <ada@example.com>'" in conf


def test_conf_falls_back_to_unknown_author_without_pyproject_authors_or_license(
    tmp_path: Path,
):
    conf = conf_py(tmp_path, include_authors=False)
    assert "copyright = 'unknown author'" in conf


def test_conf_reads_year_and_author_from_license_copyright_notice(tmp_path: Path):
    conf = conf_py(
        tmp_path,
        license="Copyright (c) 2019, Grace Hopper\n\nAll rights reserved.\n",
        include_authors=False,
    )
    assert "copyright = '2019, Grace Hopper'" in conf


def test_conf_pyproject_author_takes_precedence_over_license_author(tmp_path: Path):
    conf = conf_py(
        tmp_path,
        license="Copyright (c) 2019, Grace Hopper\n",
        authors=[{"name": "Ada Lovelace"}],
    )
    assert "author = 'Ada Lovelace'" in conf
    assert "copyright = '2019, Ada Lovelace'" in conf


def test_conf_ignores_license_without_a_recognizable_copyright_notice(
    tmp_path: Path,
):
    """
    A LICENSE with no "Copyright <year>" line is not an error: the year is
    simply omitted and the author falls back like when there is no LICENSE.
    """
    conf = conf_py(
        tmp_path, license="This software is provided as-is.\n", include_authors=False
    )
    assert "copyright = 'unknown author'" in conf


def test_conf_includes_default_sphinx_extensions_and_theme(tmp_path: Path):
    conf = conf_py(tmp_path)
    assert (
        "extensions = ['sphinx.ext.autodoc', 'sphinx.ext.napoleon', "
        "'sphinx.ext.viewcode', 'sphinx_mdinclude']"
    ) in conf
    assert "html_theme = 'alabaster'" in conf


def test_conf_sets_release_from_the_project_version(tmp_path: Path):
    conf = conf_py(tmp_path, version="1.2.3")
    assert "release = '1.2.3'" in conf


def test_conf_accepts_an_author_with_only_an_email(tmp_path: Path):
    """Regression: PEP 621 allows it, and it used to raise KeyError."""
    conf = conf_py(tmp_path, authors=[{"email": "team@example.com"}])
    assert "author = 'unknown author <team@example.com>'" in conf


@pytest.mark.parametrize(
    ("license_name", "notice", "copyright"),
    [
        ("LICENSE", "Copyright (C) 2021 Foo Bar", "2021, Foo Bar"),
        ("LICENSE.txt", "Copyright © 2018-2024 Foo Bar", "2018, Foo Bar"),
        ("COPYING", "COPYRIGHT 2020, Foo Bar", "2020, Foo Bar"),
        ("LICENSE.md", "Copyright (c) 2022", "2022, unknown author"),
        (
            "LICENSE",
            "GPL v3\n Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>\n"
            "Copyright (C) <year>  <name of author>\n",
            "unknown author",
        ),
        (
            "COPYING",
            "Copyright (C) 2007 Free Software Foundation, Inc.\n\nCopyright 2023 Foo Bar",
            "2023, Foo Bar",
        ),
    ],
)
def test_conf_reads_copyright_notice_variants(tmp_path: Path, license_name, notice, copyright):
    make_loadable_project(tmp_path, name="acme", include_authors=False)
    write(tmp_path / license_name, f"{notice}\n\nPermission is granted.\n")
    doc, tree = generate(tmp_path)

    assert f"copyright = {copyright!r}" in tree.files[doc.doc_root / "conf.py"].content


def test_conf_puts_the_import_root_on_sys_path(tmp_path: Path):
    """Regression: Sphinx could only import an uninstalled project inside
    doc0's own process, so Read the Docs, ``doc0 serve`` and a plain
    sphinx-build failed."""
    make_pyproject_toml(tmp_path, name="acme", module_root="src")
    make_package(tmp_path / "src" / "acme")
    doc, tree = generate(tmp_path)
    conf = tree.files[doc.doc_root / "conf.py"].content

    namespace = {"__file__": str(doc.doc_root / "conf.py")}
    import sys

    saved = list(sys.path)
    try:
        exec(conf, namespace)
        assert sys.path[0] == str(tmp_path / "src")
    finally:
        sys.path[:] = saved


# ---------------------------------------------------------------------------
# init(): writing the tree
# ---------------------------------------------------------------------------


def test_init_writes_the_generated_tree(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    tree = doc.generate()

    doc.init()

    for path, file in tree.files.items():
        assert path.read_text() == file.content, path
    assert (doc.doc_root / "_static").is_dir()


def test_init_overwrites_owned_files_but_keeps_user_owned_ones(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    write(doc.doc_root / "conf.py", "# Generated by doc0: stale\n")
    write(doc.doc_root / "index.rst", ".. Generated by doc0: stale\n")
    write(doc.doc_root / "requirements.txt", "my-requirements\n")
    write(tmp_path / ".readthedocs.yml", "# my rtd config\n")

    doc.init()

    assert "project = 'acme'" in (doc.doc_root / "conf.py").read_text()
    assert "Welcome to the acme" in (doc.doc_root / "index.rst").read_text()
    assert (doc.doc_root / "requirements.txt").read_text() == "my-requirements\n"
    assert (tmp_path / ".readthedocs.yml").read_text() == "# my rtd config\n"


def test_init_removes_stale_api_pages(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    write(doc.doc_root / "api" / "removed_module.rst", ".. Generated by doc0\n\nstale\n")
    write(doc.doc_root / "api" / "old_module.rst", "old\n===\n\n.. automodule:: old\n")

    doc.init()

    assert sorted(p.name for p in (doc.doc_root / "api").iterdir()) == [
        "_index.rst",
        "acme.rst",
    ]


def test_init_adopts_files_generated_by_older_doc0_versions(tmp_path: Path):
    """The files as doc0 0.2.3 generated them, without the notice."""
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    legacy = {
        "conf.py": (
            "project = 'acme'\ncopyright = '2026, Ada'\nauthor = 'Ada'\n"
            "extensions = ['sphinx.ext.autodoc', 'sphinx_mdinclude']\n"
            "templates_path = ['_templates']\nhtml_theme = 'alabaster'\n"
            "html_static_path = ['_static']\n"
            "exclude_patterns = ['_readme.md', 'requirements.txt']"
        ),
        "index.rst": (
            "Welcome to the acme documentation!\n==================================\n"
            ".. mdinclude:: _readme.md\n\n\nTable of contents\n-----------------\n\n"
            ".. toctree::\n   :maxdepth: 3\n\n   user-guide\n   api/_index"
        ),
        "_readme.md": "Old readme body.\n",
        "api/_index.rst": (
            "Modules\n=======\n\n.. toctree::\n   :maxdepth: 2\n   :caption: Contents:\n\n"
            "   acme\n   acme.gone"
        ),
        "api/acme.gone.rst": "acme.gone\n=========\n\n.. automodule:: acme.gone\n   :members:",
    }
    for rel, content in legacy.items():
        write(doc.doc_root / rel, content)

    doc.init()

    assert "Generated by doc0" in (doc.doc_root / "conf.py").read_text()
    assert "Generated by doc0" in (doc.doc_root / "index.rst").read_text()
    assert not (doc.doc_root / "api" / "acme.gone.rst").exists()


@pytest.mark.parametrize(
    ("rel", "content"),
    [
        ("api/extras.rst", "Extras\n======\n\nNotes.\n\n.. automodule:: acme._impl\n"),
        ("index.rst", "My docs\n=======\n\n.. mdinclude:: _readme.md\n\n.. toctree::\n   api/_index\n"),
        ("conf.py", "project = 'acme'\nexclude_patterns = ['_readme.md', 'requirements.txt']\nextensions = []\n"),
    ],
)
def test_init_does_not_mistake_hand_written_files_for_legacy_ones(tmp_path: Path, rel, content):
    """Regression: legacy files were recognized by a directive anywhere in
    them, so hand-written pages using it were deleted or overwritten."""
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    doc.init()
    path = write(doc.doc_root / rel, content)

    with pytest.raises(UnmanagedFilesError):
        doc.init()

    assert path.read_text() == content


def test_init_leaves_hidden_files_in_owned_dirs_alone(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    ds_store = doc.doc_root / "api" / ".DS_Store"
    ds_store.parent.mkdir(parents=True)
    ds_store.write_bytes(b"\x00\x01\xff")

    doc.init()

    assert ds_store.read_bytes() == b"\x00\x01\xff"


def test_generate_does_not_gitignore_files_an_old_readthedocs_config_needs(
    tmp_path: Path, caplog
):
    """An old .readthedocs.yml runs Sphinx on the committed docs: ignoring
    the generated files would publish a site without new pages."""
    make_loadable_project(tmp_path, name="acme")
    write(tmp_path / ".readthedocs.yml", "version: 2\nsphinx:\n  configuration: docs/conf.py\n")

    with caplog.at_level("WARNING"):
        doc, tree = generate(tmp_path)

    assert doc.doc_root / ".gitignore" not in tree.files
    assert ".readthedocs.yml runs Sphinx on the committed docs" in caplog.text


def test_generate_gitignores_generated_files_with_doc0_readthedocs_config(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    Doc0.load(tmp_path).init()

    doc, tree = generate(tmp_path)

    assert doc.doc_root / ".gitignore" in tree.files


@pytest.mark.parametrize(
    "user_file", ["conf.py", "index.rst", "api/notes.rst", "api/diagram.png"]
)
def test_init_refuses_to_overwrite_or_delete_user_files(tmp_path: Path, user_file):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    path = doc.doc_root / user_file
    path.parent.mkdir(parents=True)
    content = b"\x89PNG\xff" if user_file.endswith(".png") else b"My own content.\n"
    path.write_bytes(content)

    with pytest.raises(UnmanagedFilesError) as excinfo:
        doc.init()

    assert excinfo.value.paths == [path]
    assert path.read_bytes() == content
    assert not (doc.doc_root / "api" / "acme.rst").exists()

    doc.init(force=True)

    assert not path.exists() or "Generated by doc0" in path.read_text()


def test_init_writes_nothing_when_refusing(tmp_path: Path):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    write(doc.doc_root / "api" / "notes.rst", "Notes.\n")

    with pytest.raises(UnmanagedFilesError):
        doc.init()

    assert sorted(p.name for p in doc.doc_root.rglob("*")) == ["api", "notes.rst"]


def test_init_does_not_rewrite_unchanged_files(tmp_path: Path):
    """``doc0 serve`` runs init before each rebuild: rewriting unchanged
    files would make the watcher rebuild forever."""
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)
    doc.init()
    page = doc.doc_root / "api" / "acme.rst"
    before = page.stat().st_mtime_ns
    import os

    os.utime(page, ns=(before - 10**9, before - 10**9))

    doc.init()

    assert page.stat().st_mtime_ns == before - 10**9


def test_init_keeps_an_existing_readthedocs_yaml(tmp_path: Path):
    """Regression: only .readthedocs.yml was checked, so a project with
    .readthedocs.yaml ended up with both."""
    make_loadable_project(tmp_path, name="acme")
    write(tmp_path / ".readthedocs.yaml", "version: 2\n")

    Doc0.load(tmp_path).init()

    assert not (tmp_path / ".readthedocs.yml").exists()


def test_init_with_custom_docs_dir_writes_only_there(tmp_path: Path):
    """Regression for requirements.txt landing in docs/ and README.md at the root."""
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path, docs="site")

    doc.init()

    site = tmp_path / "site"
    assert (site / "requirements.txt").is_file()
    assert (site / "_readme.md").is_file()
    assert (site / "_static").is_dir()
    assert not (tmp_path / "docs").exists()
    assert not (tmp_path / "README.md").exists()


# ---------------------------------------------------------------------------
# build() / serve() / test()
# ---------------------------------------------------------------------------


def test_build_initializes_docs_and_invokes_sphinx_with_expected_argv(
    tmp_path: Path, fake_sphinx: dict[str, Recorder]
):
    make_loadable_project(tmp_path, name="acme")

    doc = Doc0.load(tmp_path)
    doc.build()

    assert (doc.doc_root / "conf.py").exists()
    assert (doc.doc_root / "index.rst").exists()
    (argv,) = fake_sphinx["build"].calls
    assert argv == [str(doc.doc_root), str(doc.root / "dist" / "docs")]
    assert not fake_sphinx["serve"].calls


@pytest.mark.parametrize("returncode", [0, 2])
def test_build_returns_the_sphinx_exit_status(
    tmp_path: Path, fake_sphinx: dict[str, Recorder], returncode: int
):
    """Regression: build() used to drop Sphinx's exit status, so a failed
    build still looked successful."""
    make_loadable_project(tmp_path, name="acme")
    fake_sphinx["build"].returncode = returncode

    assert Doc0.load(tmp_path).build() == returncode


def test_build_always_forces_conf_and_index_regeneration(tmp_path: Path, fake_sphinx):
    make_loadable_project(tmp_path, name="acme")

    doc = Doc0.load(tmp_path)
    doc.doc_root.mkdir(parents=True)

    write(doc.doc_root / "conf.py", "# Generated by doc0: stale\n")
    write(doc.doc_root / "index.rst", ".. Generated by doc0: stale\n")

    doc.build()

    assert "project = 'acme'" in (doc.doc_root / "conf.py").read_text()
    assert (
        "Welcome to the acme documentation!" in (doc.doc_root / "index.rst").read_text()
    )


def test_serve_initializes_docs_and_invokes_sphinx_autobuild_with_expected_argv(
    tmp_path: Path, fake_sphinx: dict[str, Recorder]
):
    make_loadable_project(tmp_path, name="acme")
    doc = Doc0.load(tmp_path)

    doc.serve()

    assert (doc.doc_root / "conf.py").exists()
    (argv,) = fake_sphinx["serve"].calls
    assert argv[:2] == [str(doc.doc_root), str(doc.root / "dist" / "docs")]
    # Source changes regenerate the API pages before each rebuild.
    assert argv[argv.index("--watch") + 1] == str(tmp_path / "acme.py")
    pre_build = shlex.split(argv[argv.index("--pre-build") + 1])
    assert pre_build[1:] == ["-P", "-m", "doc0", "init", "--root", str(tmp_path), "--theme", "alabaster"]
    assert re.search(argv[argv.index("--re-ignore") + 1], "acme/__pycache__/x.pyc")
    assert argv[argv.index("--ignore") + 1] == str(doc.doc_root / "api")
    assert "--post-build" not in argv
    assert not fake_sphinx["build"].calls


def test_build_in_strict_mode_turns_sphinx_warnings_into_errors(
    tmp_path: Path, fake_sphinx: dict[str, Recorder]
):
    make_loadable_project(tmp_path, name="acme")

    Doc0.load(tmp_path, strict=True).build()

    (argv,) = fake_sphinx["build"].calls
    assert argv[2:] == ["-W", "--keep-going"]


DOCTEST_PROJECT = {
    "acme/__init__.py": '''
        """
        Acme.

        >>> 1 + 1
        2
        """
        from ._core import double as double
        ''',
    "acme/_core.py": '''
        def double(x):
            """
            >>> double(2)
            4
            """
            return x * 2
        ''',
    "acme/ops.py": '''
        """Ops."""
        __all__ = ["neg"]

        def neg(x):
            """
            >>> neg(1)
            {neg_result}
            """
            return -x
        ''',
}


@pytest.mark.parametrize(("neg_result", "status"), [("-1", 0), ("1", 1)])
def test_test_runs_doctests_of_documented_modules_and_reexports(
    tmp_path: Path, capsys, neg_result, status
):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    for rel, source in DOCTEST_PROJECT.items():
        write(tmp_path / rel, source.replace("{neg_result}", neg_result))

    assert Doc0.load(tmp_path).test() == status

    out = capsys.readouterr().out
    assert f"doc0: {3 - status} doctests passed, {status} failed" in out


def test_test_skips_doctests_of_objects_reexported_from_other_packages(
    tmp_path: Path, capsys
):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    make_package(
        tmp_path / "acme",
        all_=["mean", "Fraction"],
        body="from statistics import mean\nfrom fractions import Fraction\n",
    )

    assert Doc0.load(tmp_path).test() == 0
    assert "no doctests found" in capsys.readouterr().out


def test_serve_in_strict_mode_is_strict_on_every_rebuild(
    tmp_path: Path, fake_sphinx: dict[str, Recorder]
):
    make_loadable_project(tmp_path, name="acme")

    Doc0.load(tmp_path, strict=True).serve()

    (argv,) = fake_sphinx["serve"].calls
    assert "-W" in argv
    assert "--strict" in shlex.split(argv[argv.index("--pre-build") + 1])


def test_test_reports_when_there_are_no_doctests(tmp_path: Path, capsys):
    make_loadable_project(tmp_path, name="acme")

    assert Doc0.load(tmp_path).test() == 0
    assert "no doctests found" in capsys.readouterr().out


# --- maturin projects -------------------------------------------------------


def test_generate_for_a_maturin_project_does_not_put_the_source_tree_on_sys_path(tmp_path):
    make_maturin_scenario(tmp_path, installed=True)

    tree = Doc0.load(tmp_path).generate()

    conf = tree.files[tmp_path / "docs" / "conf.py"].content
    assert "sys.path" not in conf


def test_generate_asks_read_the_docs_for_the_rust_toolchain_only_for_maturin(tmp_path):
    make_maturin_scenario(tmp_path, installed=True)

    rtd = Doc0.load(tmp_path).generate().files[tmp_path / ".readthedocs.yml"].content

    assert '  tools:\n    python: "3.13"\n    rust: "latest"\n' in rtd


def test_generate_does_not_ask_read_the_docs_for_rust_in_python_projects(tmp_path):
    make_loadable_project(tmp_path, name="acme")

    rtd = Doc0.load(tmp_path).generate().files[tmp_path / ".readthedocs.yml"].content

    assert "rust" not in rtd
