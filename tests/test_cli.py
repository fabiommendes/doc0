"""
Scenario tests for doc0's console-script public API: the doc0 CLI
(installed via ``[project.scripts] doc0 = "doc0.cli:main"``).

Doc0's own build()/serve()/test() behavior is already covered end-to-end in
test_base.py. Here we drive the CLI boundary itself with Typer's CliRunner
and patch Doc0's methods to confirm the commands parse arguments correctly
and wire up to the right calls -- this is what the CLI, as a distinct
public entry point, is responsible for.
"""

from __future__ import annotations

import os
import re

import pytest
from conftest import make_maturin_scenario, make_module_file, make_package, make_pyproject_toml, write
from typer.testing import CliRunner

from doc0 import Doc0
from doc0.cli import app

runner = CliRunner()


@pytest.fixture
def project(tmp_path, monkeypatch):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def record_calls(monkeypatch):
    calls: list[tuple[str, tuple]] = []
    for method in ("init", "build", "serve", "test"):

        def make_fake(name):
            def fake(self, *a, **kw):
                calls.append((name, a))
                return 0

            return fake

        monkeypatch.setattr(Doc0, method, make_fake(method))
    return calls


def test_build_command_invokes_doc0_build(project, record_calls):
    result = runner.invoke(app, ["build"])

    assert result.exit_code == 0
    assert record_calls == [("build", ())]


def test_build_command_accepts_theme_option(project, record_calls, monkeypatch):
    themes = []
    monkeypatch.setattr(Doc0, "build", lambda self, force: themes.append(self.theme))

    result = runner.invoke(app, ["build", "--theme", "sphinx_rtd_theme"])

    assert result.exit_code == 0
    assert themes == ["sphinx_rtd_theme"]


def test_build_command_rejects_invalid_theme(project, record_calls):
    result = runner.invoke(app, ["build", "--theme", "bad theme"])

    assert result.exit_code != 0
    assert not record_calls


def test_serve_command_invokes_doc0_serve(project, record_calls):
    result = runner.invoke(app, ["serve"])

    assert result.exit_code == 0
    assert record_calls == [("serve", ())]


def test_serve_command_accepts_theme_option(project, record_calls, monkeypatch):
    themes = []
    monkeypatch.setattr(Doc0, "serve", lambda self, force: themes.append(self.theme))

    result = runner.invoke(app, ["serve", "--theme", "sphinx_rtd_theme"])

    assert result.exit_code == 0
    assert themes == ["sphinx_rtd_theme"]


def test_test_command_invokes_doc0_test(project, record_calls):
    result = runner.invoke(app, ["test"])

    assert result.exit_code == 0
    assert record_calls == [("test", ())]


def test_init_command_invokes_doc0_init(project, record_calls):
    result = runner.invoke(app, ["init"])

    assert result.exit_code == 0
    assert record_calls == [("init", ())]


def test_test_command_exits_1_when_a_doctest_fails(tmp_path, monkeypatch):
    make_pyproject_toml(tmp_path, name="acme", build_backend="uv_build", module_name="acme")
    make_module_file(tmp_path / "acme.py", docstring="Acme.\n\n>>> 1 + 1\n3\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["test"])

    assert result.exit_code == 1
    assert "1 failed" in result.output


def test_commands_accept_a_root_option(tmp_path, monkeypatch, fake_sphinx):
    themed_project(tmp_path / "proj", None)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["init", "--root", str(tmp_path / "proj")])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "proj" / "docs" / "conf.py").is_file()


# ---------------------------------------------------------------------------
# Problems in the user's project: a message, not doc0's traceback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["init", "build", "serve", "test"])
def test_missing_manifest_is_a_clean_error(tmp_path, monkeypatch, fake_sphinx, command):
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, [command])

    assert result.exit_code == 1
    assert "error: No supported project found" in result.output
    assert "Traceback" not in result.output


def test_undetected_layout_is_a_clean_error(project, fake_sphinx):
    result = runner.invoke(app, ["build"])

    assert result.exit_code == 1
    assert "error: Could not determine the layout" in result.output
    assert "Traceback" not in result.output


def test_user_files_in_docs_are_a_clean_error_unless_forced(tmp_path, monkeypatch, fake_sphinx):
    themed_project(tmp_path, None)
    write(tmp_path / "docs" / "conf.py", "# my own Sphinx config\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["build"])

    assert result.exit_code == 1
    assert "--force" in result.output
    assert not fake_sphinx["build"].calls

    result = runner.invoke(app, ["build", "--force"])

    assert result.exit_code == 0, result.output
    assert "Generated by doc0" in (tmp_path / "docs" / "conf.py").read_text()


def test_import_error_in_the_project_shows_the_project_traceback(tmp_path, monkeypatch):
    themed_project(tmp_path, None)
    write(tmp_path / "acme.py", "import not_installed_dep\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == 1
    assert "error: could not import the project" in result.output
    assert "ModuleNotFoundError: No module named 'not_installed_dep'" in result.output
    assert "doc0: while importing module 'acme'" in result.output


def test_strict_makes_a_broken_submodule_fatal(tmp_path, monkeypatch):
    make_pyproject_toml(tmp_path, name="acme", build_backend=None)
    make_package(tmp_path / "acme")
    make_module_file(tmp_path / "acme" / "extra.py", body="import not_installed_dep\n")
    monkeypatch.chdir(tmp_path)

    assert runner.invoke(app, ["init"]).exit_code == 0
    result = runner.invoke(app, ["init", "--strict"])

    assert result.exit_code == 1
    assert "acme.extra" in result.output


def test_no_args_shows_help_and_does_not_run_any_command(project, record_calls):
    result = runner.invoke(app, [])

    assert not record_calls
    assert "doc0" in result.output or result.exit_code == 0


def test_main_entry_point_runs_the_app(project, record_calls, monkeypatch):
    """``doc0.cli.main`` is the console-script entry point installed as
    ``doc0``; it should simply invoke the Typer app."""
    import sys

    from doc0.cli import main

    monkeypatch.setattr(sys, "argv", ["doc0", "build"])

    with pytest.raises(SystemExit) as excinfo:
        main()

    assert excinfo.value.code in (0, None)
    assert record_calls == [("build", ())]


# ---------------------------------------------------------------------------
# --theme end to end: CLI flag + pyproject -> conf.py, via a real build/serve
# (Sphinx itself stubbed by fake_sphinx)
# ---------------------------------------------------------------------------


def themed_project(root, pyproject_theme):
    extra = ""
    if pyproject_theme is not None:
        extra = f'\n[tool.doc-zero]\ntheme = "{pyproject_theme}"\n'
    make_pyproject_toml(
        root, name="acme", build_backend="uv_build", module_name="acme", extra_toml=extra
    )
    make_module_file(root / "acme.py", docstring="Acme.", all_=[])


@pytest.mark.parametrize("command", ["build", "serve"])
@pytest.mark.parametrize(
    ("flag", "pyproject_theme", "expected"),
    [
        pytest.param(None, None, "alabaster", id="default"),
        pytest.param(None, "rtd", "sphinx_rtd_theme", id="pyproject-alias"),
        pytest.param("furo", "rtd", "furo", id="flag-wins"),
        pytest.param("readthedocs", None, "sphinx_rtd_theme", id="flag-alias"),
    ],
)
def test_theme_reaches_conf_py(
    tmp_path, monkeypatch, fake_sphinx, command, flag, pyproject_theme, expected
):
    themed_project(tmp_path, pyproject_theme)
    monkeypatch.chdir(tmp_path)
    args = [command] + ([] if flag is None else ["--theme", flag])

    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    conf = (tmp_path / "docs" / "conf.py").read_text()
    assert f"html_theme = {expected!r}" in conf
    assert len(fake_sphinx[command].calls) == 1


@pytest.mark.parametrize("command", ["build", "serve"])
@pytest.mark.parametrize(
    ("flag", "pyproject_theme", "source"),
    [
        pytest.param("bad theme", None, "--theme", id="invalid-flag"),
        pytest.param(None, "bad theme", "tool.doc-zero", id="invalid-pyproject"),
    ],
)
def test_invalid_theme_is_a_clean_usage_error_naming_its_source(
    tmp_path, monkeypatch, fake_sphinx, command, flag, pyproject_theme, source
):
    themed_project(tmp_path, pyproject_theme)
    monkeypatch.chdir(tmp_path)
    args = [command] + ([] if flag is None else ["--theme", flag])

    result = runner.invoke(app, args)

    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)  # no traceback
    # Typer forces rich styling under GITHUB_ACTIONS, which splits "--theme".
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "'bad theme'" in output
    assert source in output
    assert not fake_sphinx[command].calls
    assert not (tmp_path / "docs").exists()


def test_build_exits_with_the_sphinx_exit_status(tmp_path, monkeypatch, fake_sphinx):
    """Regression: `doc0 build` exited 0 even when Sphinx failed."""
    themed_project(tmp_path, None)
    monkeypatch.chdir(tmp_path)
    fake_sphinx["build"].returncode = 2

    result = runner.invoke(app, ["build"])

    assert result.exit_code == 2


def test_import_error_inside_doc0_itself_keeps_its_traceback(project, monkeypatch):
    def broken(self, **kwargs):
        raise ImportError("a bug in doc0")

    monkeypatch.setattr(Doc0, "init", broken)

    result = runner.invoke(app, ["init"])

    assert isinstance(result.exception, ImportError)


def test_init_exits_1_with_a_short_message_when_the_maturin_extension_is_missing(tmp_path):
    make_maturin_scenario(tmp_path, installed=True, extension_installed=False)

    result = runner.invoke(app, ["init", "--root", str(tmp_path)])

    assert result.exit_code == 1
    assert "Install the project first" in result.output
    assert "Traceback" not in result.output


def test_flat_maturin_project_is_imported_from_the_environment_when_run_from_its_root(tmp_path):
    """
    The package directory sits in the project root, without its compiled
    extension. ``python -m doc0`` puts the cwd first on ``sys.path`` and would
    import that copy; the ``-P`` of the Read the Docs and serve commands
    doesn't.
    """
    import subprocess
    import sys

    from doc0.base import READTHEDOCS_TEMPLATE

    write(tmp_path / "pyproject.toml", """\
        [project]
        name = "flatpkg"
        version = "0.1.0"

        [build-system]
        requires = ["maturin"]
        build-backend = "maturin"

        [tool.maturin]
        module-name = "flatpkg._core"
        """)
    body = '"""Flat."""\nfrom ._core import hello\n__all__ = ["hello"]\n'
    make_package(tmp_path / "flatpkg", body=body.split('"""\n', 1)[1])
    site = tmp_path.parent / (tmp_path.name + "-site")
    make_package(site / "flatpkg", body=body.split('"""\n', 1)[1])
    write(site / "flatpkg" / "_core.py", "def hello():\n    'Say hi.'\n")

    assert "python -P -m doc0 build" in READTHEDOCS_TEMPLATE
    result = subprocess.run(
        [sys.executable, "-P", "-m", "doc0", "init", "--root", "."],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(site)},
        capture_output=True, text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "flatpkg.hello" in (tmp_path / "docs" / "api" / "flatpkg.rst").read_text()
