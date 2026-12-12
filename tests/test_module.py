"""
Scenario tests for doc0's module-loading public API: ModuleSpec and Module.
"""

from __future__ import annotations

import sys

import pytest
from conftest import make_maturin_scenario, make_module_file, make_package, write

from doc0 import Module, ModuleSpec
from doc0.errors import Doc0Error
from doc0.module import find_public_modules

# ---------------------------------------------------------------------------
# ModuleSpec construction
# ---------------------------------------------------------------------------


def test_modulespec_rejects_missing_path(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        ModuleSpec(name="ghost", path=tmp_path / "nope.py")


def test_modulespec_rejects_non_python_file(tmp_path):
    not_python = tmp_path / "data.txt"
    not_python.write_text("hello")
    with pytest.raises(ValueError, match="not a Python file"):
        ModuleSpec(name="data", path=not_python)


def test_modulespec_for_init_py_normalizes_to_package_dir(tmp_path):
    pkg_dir = make_package(tmp_path / "pkg")
    spec = ModuleSpec(name="pkg", path=pkg_dir / "__init__.py")
    assert spec.path == pkg_dir
    assert spec.is_package is True
    assert spec.source_path == pkg_dir / "__init__.py"


def test_modulespec_for_plain_file_is_not_a_package(tmp_path):
    module_file = make_module_file(tmp_path / "leaf.py")
    spec = ModuleSpec(name="leaf", path=module_file)
    assert spec.is_package is False
    assert spec.source_path == module_file


# ---------------------------------------------------------------------------
# load_module()
# ---------------------------------------------------------------------------


def test_load_module_on_a_package_should_work(tmp_path):
    """
    load_module() uses source_path (the package's __init__.py) plus
    submodule_search_locations to build the spec, so package-shaped
    modules -- not just single files -- load correctly.
    """
    pkg_dir = make_package(
        tmp_path / "greetings",
        docstring="Greeting utilities.",
        all_=["hello"],
    )
    spec = ModuleSpec(name="greetings", path=pkg_dir)
    mod = spec.load_module()
    assert mod.module.__doc__ == "Greeting utilities."


def test_load_module_for_single_file_module_exposes_docstring_and_exports(tmp_path):
    module_file = make_module_file(
        tmp_path / "greetings.py",
        docstring="Greeting utilities.",
        all_=["hello"],
    )
    spec = ModuleSpec(name="greetings", path=module_file)

    module = spec.load_module()

    assert isinstance(module, Module)
    assert module.name == "greetings"
    assert module.source_path == module_file
    assert module.docstring == "Greeting utilities."
    assert module.exports == ["hello"]


def test_load_module_for_module_without_all_reports_no_exports(tmp_path):
    # Omitting all_ entirely (the default) means no __all__ is written.
    module_file = make_module_file(tmp_path / "plain.py", docstring="Plain module.")

    spec = ModuleSpec(name="plain", path=module_file)
    module = spec.load_module()

    assert module.docstring == "Plain module."
    assert module.exports is None


def test_load_module_reuses_already_imported_module(tmp_path, monkeypatch):
    import sys
    import types

    fake = types.ModuleType("already_loaded")
    fake.__doc__ = "cached"
    monkeypatch.setitem(sys.modules, "already_loaded", fake)

    module_file = make_module_file(tmp_path / "unused.py", docstring="unused")
    spec = ModuleSpec(name="already_loaded", path=module_file)

    module = spec.load_module()

    assert module.module is fake
    assert module.docstring == "cached"


def test_load_module_raises_for_invalid_source(tmp_path):
    module_file = make_module_file(
        tmp_path / "broken.py", body="this is not valid python !!!"
    )
    spec = ModuleSpec(name="broken", path=module_file)

    with pytest.raises(SyntaxError):
        spec.load_module()


# ---------------------------------------------------------------------------
# iter_submodules()
# ---------------------------------------------------------------------------


def test_iter_submodules_walks_files_and_packages_in_sorted_order(tmp_path):
    root = make_package(tmp_path / "app")
    make_module_file(root / "util.py")
    sub_pkg = make_package(root / "sub")
    make_module_file(sub_pkg / "deep.py")

    spec = ModuleSpec(name="app", path=root)
    found = [s.name for s in spec.iter_submodules()]

    # A package's own __init__.py is the package itself, never a submodule.
    assert found == ["app.sub", "app.sub.deep", "app.util"]


def test_iter_submodules_order_does_not_depend_on_creation_order(tmp_path):
    root = make_package(tmp_path / "app")
    for name in ("zeta", "alpha", "mid", "beta"):
        make_module_file(root / f"{name}.py")

    spec = ModuleSpec(name="app", path=root)

    assert [s.name for s in spec.iter_submodules()] == [
        "app.alpha",
        "app.beta",
        "app.mid",
        "app.zeta",
    ]


def test_iter_submodules_skip_private_excludes_underscore_prefixed(tmp_path):
    root = make_package(tmp_path / "app")
    make_module_file(root / "public.py")
    make_module_file(root / "_private.py")
    make_package(root / "_hidden")
    make_module_file(root / "_hidden" / "inner.py")

    spec = ModuleSpec(name="app", path=root)
    found = [s.name for s in spec.iter_submodules(skip_private=True)]

    assert found == ["app.public"]


def test_iter_submodules_skips_names_that_are_not_python_identifiers(tmp_path):
    root = make_package(tmp_path / "app")
    make_module_file(root / "ok.py")
    make_module_file(root / "my-script.py")
    make_module_file(root / "static-files" / "helper.py")

    spec = ModuleSpec(name="app", path=root)

    assert [s.name for s in spec.iter_submodules()] == ["app.ok"]


def test_iter_submodules_on_a_plain_module_yields_nothing(tmp_path):
    module_file = make_module_file(tmp_path / "leaf.py")
    spec = ModuleSpec(name="leaf", path=module_file)

    assert list(spec.iter_submodules()) == []


def test_iter_submodules_recurses_into_dir_without_init_but_does_not_yield_it(tmp_path):
    root = make_package(tmp_path / "app")
    (root / "not_a_package").mkdir()
    (root / "not_a_package" / "readme.txt").write_text("hi")
    (root / "not_a_package" / "orphan.py").write_text("x = 1\n")

    spec = ModuleSpec(name="app", path=root)
    found = [s.name for s in spec.iter_submodules()]

    # The directory itself is never yielded as a spec (no __init__.py), but
    # iter_submodules still recurses into it and picks up .py files there.
    assert found == ["app.not_a_package.orphan"]


# ---------------------------------------------------------------------------
# find_public_modules()
# ---------------------------------------------------------------------------
#
# Each row is a fixture tree under tmp_path: path -> docstring (None = no
# docstring). Paths ending in "/" are packages; "ns/x.py" under a dir with
# no "/"-entry is a plain (namespace) directory. The roots are given as
# (name, relative path); the expected value is the ordered list of names.

DOC = "Documented."

PUBLIC_MODULE_CASES = [
    pytest.param(
        {"solo.py": None},
        [("solo", "solo.py")],
        ["solo"],
        id="root-module-is-public-even-without-docstring",
    ),
    pytest.param(
        {
            "pm_a/": DOC,
            "pm_a/zeta.py": DOC,
            "pm_a/alpha.py": DOC,
            "pm_a/nodoc.py": None,
            "pm_a/_private.py": DOC,
            "pm_a/_hidden/": DOC,
            "pm_a/_hidden/inner.py": DOC,
        },
        [("pm_a", "pm_a")],
        ["pm_a", "pm_a.alpha", "pm_a.zeta"],
        id="private-and-docstringless-submodules-are-skipped",
    ),
    pytest.param(
        {
            "pm_b/": None,
            "pm_b/sub/": DOC,
            "pm_b/sub/deep.py": DOC,
            "pm_b/ns/orphan.py": DOC,
            "pm_b/undocumented/": None,
            "pm_b/undocumented/inner.py": DOC,
        },
        [("pm_b", "pm_b")],
        [
            "pm_b",
            "pm_b.ns.orphan",
            "pm_b.sub",
            "pm_b.sub.deep",
            "pm_b.undocumented.inner",
        ],
        id="nested-packages-and-namespace-dirs",
    ),
    pytest.param(
        {"pm_one/": DOC, "pm_one/x.py": DOC, "pm_two/": DOC, "pm_two/y.py": DOC},
        [("pm_one", "pm_one"), ("pm_two", "pm_two")],
        ["pm_one", "pm_two", "pm_one.x", "pm_two.y"],
        id="roots-first-then-submodules-of-each-root",
    ),
]


def build_tree(root, tree):
    for rel, docstring in tree.items():
        if rel.endswith("/"):
            make_package(root / rel.rstrip("/"), docstring=docstring)
        else:
            make_module_file(root / rel, docstring=docstring)


@pytest.mark.parametrize(("tree", "roots", "expected"), PUBLIC_MODULE_CASES)
def test_find_public_modules(tmp_path, tree, roots, expected):
    build_tree(tmp_path, tree)
    specs = [ModuleSpec(name=name, path=tmp_path / rel) for name, rel in roots]

    modules = find_public_modules(specs)

    assert [m.name for m in modules] == expected
    assert all(isinstance(m, Module) for m in modules)


def test_find_public_modules_warns_about_missing_or_empty_all(tmp_path, caplog):
    pkg = make_package(tmp_path / "pm_w", docstring="Root, no __all__.")
    make_module_file(pkg / "api.py", docstring="Public API.", all_=["thing"])
    make_module_file(pkg / "legacy.py", docstring="No __all__ here.")
    make_module_file(pkg / "empty.py", docstring="Exports nothing.", all_=[])
    # No __all__, but explicit re-exports define its API: no warning.
    make_module_file(pkg / "_impl.py", body="def run():\n    pass\n")
    make_module_file(pkg / "cli.py", docstring="CLI.", body="from ._impl import run as run\n")

    with caplog.at_level("WARNING"):
        find_public_modules([ModuleSpec(name="pm_w", path=pkg)])

    messages = [r.message for r in caplog.records if r.levelname == "WARNING"]
    assert messages == [
        "Module pm_w.empty does not export any symbols",
        "Module pm_w.legacy has no __all__ attribute",
    ]


def test_find_public_modules_skips_a_submodule_that_fails_to_import(tmp_path, caplog):
    pkg = make_package(tmp_path / "pm_skip")
    make_module_file(pkg / "ok.py", docstring="Fine.", all_=[])
    make_module_file(pkg / "optional.py", docstring="Needs an extra.", body="import not_installed_dep\n")
    make_module_file(pkg / "broken.py", docstring=None, body="this is not valid python !!!")
    make_module_file(pkg / "script.py", docstring="CLI.", body="raise SystemExit('usage: script A B')\n")

    with caplog.at_level("WARNING"):
        modules = find_public_modules([ModuleSpec(name="pm_skip", path=pkg)])

    assert [m.name for m in modules] == ["pm_skip", "pm_skip.ok"]
    skipped = [r.message for r in caplog.records if r.message.startswith("Skipping")]
    assert len(skipped) == 3
    assert skipped[0].startswith("Skipping module pm_skip.broken: SyntaxError")
    assert skipped[1].startswith("Skipping module pm_skip.optional: ModuleNotFoundError")
    assert skipped[2] == "Skipping module pm_skip.script: SystemExit: usage: script A B"


def test_find_public_modules_does_not_import_submodules_without_docstring(tmp_path):
    pkg = make_package(tmp_path / "pm_noimp")
    make_module_file(pkg / "script.py", docstring=None, body="raise SystemExit('imported!')\n")

    modules = find_public_modules([ModuleSpec(name="pm_noimp", path=pkg)])

    assert [m.name for m in modules] == ["pm_noimp"]
    assert "pm_noimp.script" not in sys.modules


@pytest.mark.parametrize(
    ("body", "error"),
    [("this is not valid python !!!", SyntaxError), ("import not_installed_dep\n", ImportError)],
)
def test_find_public_modules_strict_names_the_module_that_failed(tmp_path, body, error):
    pkg = make_package(tmp_path / "pm_err")
    broken = make_module_file(pkg / "broken.py", body=body)

    with pytest.raises(error) as excinfo:
        find_public_modules([ModuleSpec(name="pm_err", path=pkg)], strict=True)

    notes = "\n".join(getattr(excinfo.value, "__notes__", []))
    assert "broken.py" in notes
    assert error is SyntaxError or "pm_err.broken" in notes
    assert str(broken) in notes


def test_find_public_modules_root_import_error_is_always_fatal(tmp_path):
    pkg = make_package(tmp_path / "pm_root", body="import not_installed_dep\n")

    with pytest.raises(ImportError) as excinfo:
        find_public_modules([ModuleSpec(name="pm_root", path=pkg)])

    assert "pm_root" in "\n".join(excinfo.value.__notes__)


def test_find_public_modules_supports_relative_imports_in_uninstalled_project(
    tmp_path,
):
    """Regression: modules used to be executed without being registered in
    sys.modules, so ``from .util import X`` failed unless the project was
    installed."""
    pkg = make_package(tmp_path / "pm_rel", docstring="Root.", body="from .util import X\n")
    make_module_file(pkg / "util.py", docstring="Util.", body="X = 1\n")
    make_module_file(pkg / "api.py", docstring="Api.", body="from .util import X\n")

    modules = find_public_modules([ModuleSpec(name="pm_rel", path=pkg)])

    assert [m.name for m in modules] == ["pm_rel", "pm_rel.api", "pm_rel.util"]
    assert modules[1].module.X == 1


def test_find_public_modules_loads_dataclasses_with_postponed_annotations(tmp_path):
    """Regression (seen in mdq): ``@dataclass`` under ``from __future__ import
    annotations`` looks its module up in sys.modules, which crashed when the
    module was executed without being registered there."""
    pkg = make_package(tmp_path / "pm_dc", docstring="Root.")
    sub = make_package(pkg / "convert", docstring="Converters.")
    make_module_file(
        sub / "aiken.py",
        docstring="Aiken.",
        body=(
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n"
            "from ..models import Question\n"
            "\n"
            "@dataclass\n"
            "class AikenQuestion:\n"
            "    stem: str\n"
            "    question: Question | None = None\n"
        ),
    )
    make_module_file(pkg / "models.py", docstring="Models.", body="class Question: ...\n")

    modules = find_public_modules([ModuleSpec(name="pm_dc", path=pkg)])

    by_name = {m.name: m.module for m in modules}
    aiken = by_name["pm_dc.convert.aiken"]
    assert aiken.AikenQuestion("stem").stem == "stem"
    # One module object per name: the relative import sees the same models.
    assert aiken.Question is by_name["pm_dc.models"].Question


# ---------------------------------------------------------------------------
# Module.render()
# ---------------------------------------------------------------------------


def test_module_render_falls_back_to_blanket_members_without_all(tmp_path):
    module_file = make_module_file(tmp_path / "widgets.py", docstring="Widgets.")
    spec = ModuleSpec(name="widgets", path=module_file)
    module = spec.load_module()

    rendered = module.render()

    assert rendered.splitlines() == [
        "widgets",
        "=======",
        "",
        ".. automodule:: widgets",
        "   :members:",
    ]


def test_module_render_lists_all_entries_explicitly_in_order(tmp_path):
    module_file = make_module_file(
        tmp_path / "widgets.py",
        all_=["Widget", "make_widget"],
        body="class Widget:\n    pass\n\n\ndef make_widget():\n    return Widget()\n",
    )
    spec = ModuleSpec(name="widgets", path=module_file)
    module = spec.load_module()

    rendered = module.render()

    assert rendered.splitlines() == [
        "widgets",
        "=======",
        "",
        ".. automodule:: widgets",
        "",
        ".. autoclass:: widgets.Widget",
        "   :members:",
        "   :member-order: bysource",
        "",
        ".. autofunction:: widgets.make_widget",
    ]


def test_module_render_lists_explicit_reexports_when_there_is_no_all(tmp_path):
    """Packages like typer have no __all__ and expose their API with
    ``from x import y as y`` re-exports, which autodoc's ``:members:``
    skips. Those, plus public classes and functions defined in the module,
    are listed explicitly in source order."""
    pkg = make_package(tmp_path / "reexp", body=(
        "import os\n"
        "from shutil import get_terminal_size as get_terminal_size\n"
        "from . import colors as colors\n"
        "from ._impl import App as App\n"
        "from ._impl import helper\n"
        "\n"
        "def main():\n"
        "    '''Entry point.'''\n"
        "\n"
        "def _private():\n"
        "    pass\n"
    ))
    make_module_file(pkg / "colors.py", docstring="Colors.")
    make_module_file(
        pkg / "_impl.py",
        body="class App:\n    '''An app.'''\n\ndef helper():\n    pass\n",
    )
    module = ModuleSpec(name="reexp", path=pkg).load_module()

    assert module.render().splitlines() == [
        "reexp",
        "=====",
        "",
        ".. automodule:: reexp",
        "",
        ".. autofunction:: reexp.get_terminal_size",
        "",
        ".. autoclass:: reexp.App",
        "   :members:",
        "   :member-order: bysource",
        "",
        ".. autofunction:: reexp.main",
    ]


def test_module_summary_of_a_dataclass_without_docstring_and_of_a_module_that_cannot_be_analyzed(
    tmp_path,
):
    path = write(
        tmp_path / "records.py",
        """
        \"\"\"Records.\"\"\"
        from dataclasses import dataclass

        @dataclass
        class Row:
            x: int

        LIMIT = 3
        __all__ = ["Row", "LIMIT"]
        """,
    )
    module = ModuleSpec(name="records", path=path).load_module()

    assert summary_cells(module.render(summary=True)) == [
        ("Row", "class", ""),  # the signature dataclass puts in __doc__ is not a summary
        ("LIMIT", "data", ""),
    ]

    # A module that is not importable by its name has no source to analyze:
    # the data keeps its row, without a description.
    import types

    ghost = types.ModuleType("ghost")
    ghost.__all__ = ["LIMIT"]  # type: ignore[attr-defined]
    ghost.LIMIT = 3  # type: ignore[attr-defined]
    source = write(tmp_path / "ghost_source.py", "LIMIT = 3\n__all__ = ['LIMIT']\n")

    assert summary_cells(Module(source_path=source, name="ghost", module=ghost).render(summary=True)) == [
        ("LIMIT", "data", "")
    ]


def summary_cells(rendered):
    rows, cells = [], []
    for line in rendered.splitlines():
        if line.startswith("   * - "):
            cells = [line.removeprefix("   * - ").rsplit(".", 1)[1].rstrip("`")]
            rows.append(cells)
        elif line.startswith("     -"):
            cells.append(line.removeprefix("     -").strip().strip("`"))
    return [tuple(row) for row in rows]


# ---------------------------------------------------------------------------
# Projects with a compiled extension (maturin): imported from the environment
# ---------------------------------------------------------------------------


def test_maturin_project_is_imported_from_the_installed_environment(tmp_path):
    from doc0 import PyProject

    project = make_maturin_scenario(tmp_path, installed=True)

    modules = find_public_modules(PyProject(root=project).find_root_modules())

    [module] = modules
    assert module.module.__file__ == str(tmp_path / "site-packages" / "scen_pkg" / "__init__.py")
    assert str(tmp_path / "python") not in sys.path


@pytest.mark.parametrize(
    ("installed", "extension_installed"),
    [
        pytest.param(False, False, id="project-not-installed"),
        pytest.param(True, False, id="installed-without-extension"),
    ],
)
def test_maturin_project_without_its_extension_asks_to_install_it(
    tmp_path, installed, extension_installed
):
    from doc0 import PyProject
    from doc0.errors import Doc0Error

    project = make_maturin_scenario(
        tmp_path, installed=installed, extension_installed=extension_installed
    )

    with pytest.raises(Doc0Error, match=r"maturin develop.*pip install -e \..*pip install \."):
        find_public_modules(PyProject(root=project).find_root_modules())


def test_maturin_project_with_an_unrelated_import_error_keeps_it(tmp_path):
    from doc0 import PyProject

    project = make_maturin_scenario(tmp_path, installed=True)
    write(
        tmp_path / "site-packages" / "scen_pkg" / "__init__.py",
        '"""Package."""\nimport not_a_real_dependency\n',
    )

    with pytest.raises(ModuleNotFoundError, match="not_a_real_dependency"):
        find_public_modules(PyProject(root=project).find_root_modules())


def test_maturin_project_with_a_stale_extension_keeps_its_import_error(tmp_path):
    """``cannot import name`` from inside the package is not "not installed"."""
    from doc0 import PyProject

    project = make_maturin_scenario(tmp_path, installed=True)
    write(tmp_path / "site-packages" / "scen_pkg" / "_core.py", "def other():\n    pass\n")

    with pytest.raises(ImportError, match="cannot import name 'hello'") as info:
        find_public_modules(PyProject(root=project).find_root_modules())

    assert not isinstance(info.value, Doc0Error)


def test_maturin_import_failure_note_cites_where_it_was_imported_from(tmp_path):
    from doc0 import PyProject

    project = make_maturin_scenario(tmp_path, installed=True)
    write(tmp_path / "site-packages" / "scen_pkg" / "_core.py", "def other():\n    pass\n")

    with pytest.raises(ImportError) as info:
        find_public_modules(PyProject(root=project).find_root_modules())

    [note] = info.value.__notes__
    assert str(tmp_path / "site-packages") in note
    assert str(tmp_path / "python") not in note
