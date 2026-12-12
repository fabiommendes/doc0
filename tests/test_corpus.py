"""
Always-green corpus: real Sphinx builds of the projects in tests/corpus.

See tests/corpus/corpus.toml for the format and what "green" means. Local
projects build in-process on every test run; external projects are cloned
and built in their own virtualenv, and only run with ``pytest -m slow``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from doc0 import Doc0

CORPUS = Path(__file__).parent / "corpus"
MANIFEST = tomllib.loads((CORPUS / "corpus.toml").read_text())
DOC0_ROOT = Path(__file__).parent.parent


def check_pages(build_dir: Path, pages: dict[str, list[str]], *, exact: bool) -> None:
    """
    Check that each page exists and documents its objects. With ``exact``,
    the API pages must be exactly the listed ones.
    """
    assert (build_dir / "index.html").is_file()
    for page, objects in pages.items():
        path = build_dir / page
        assert path.is_file(), f"missing page {page}"
        html = path.read_text()
        missing = [obj for obj in objects if f'id="{obj}"' not in html]
        assert not missing, f"{page} does not document {missing}"

    if exact:
        built = {
            path.relative_to(build_dir).as_posix()
            for path in (build_dir / "api").glob("*.html")
            if path.name != "_index.html"
        }
        assert built == set(pages)


@pytest.mark.parametrize("name", sorted(MANIFEST["local"]))
def test_local_corpus_project_is_green(tmp_path: Path, name: str):
    project = tmp_path / name
    shutil.copytree(CORPUS / name, project)

    assert Doc0.load(project).build() == 0

    check_pages(project / "dist" / "docs", MANIFEST["local"][name]["pages"], exact=True)


@pytest.mark.parametrize("name", sorted(MANIFEST["local"]))
def test_local_corpus_project_builds_without_doc0_and_without_warnings(
    tmp_path: Path, name: str
):
    """
    Read the Docs and ``doc0 serve`` run Sphinx in a process of their own,
    where only the generated conf.py tells autodoc where the (uninstalled)
    project lives.
    """
    project = tmp_path / name
    shutil.copytree(CORPUS / name, project)
    Doc0.load(project).init()
    out = tmp_path / "html"

    result = run(
        [sys.executable, "-m", "sphinx", "-W", "--keep-going", "-q", project / "docs", out],
        cwd=tmp_path,
        check=False,
    )

    assert result.returncode == 0, result.stdout[-3000:]
    check_pages(out, MANIFEST["local"][name]["pages"], exact=True)


@pytest.mark.slow
@pytest.mark.parametrize("name", sorted(MANIFEST.get("external", {})))
def test_external_corpus_project_is_green(tmp_path: Path, name: str):
    entry = MANIFEST["external"][name]
    for tool in entry.get("needs", []):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} is not installed")
    checkout, venv = tmp_path / name, tmp_path / "venv"
    if "path" in entry:
        shutil.copytree(
            CORPUS / entry["path"],
            checkout,
            ignore=shutil.ignore_patterns("target", ".venv", "__pycache__", "node_modules"),
        )
    else:
        run(["git", "clone", "-q", "--depth", "1", "--branch", entry["ref"], entry["git"], checkout])
    project = checkout / entry.get("subdir", "")
    run(["uv", "venv", "-q", "--python", sys.executable, venv])
    # A Cargo or TypeScript project is not installed: doc0 reads it where it is.
    installed = [project] if entry.get("python", True) else []
    run(["uv", "pip", "install", "-q", "--python", venv / "bin" / "python",
         *installed, DOC0_ROOT, *entry.get("install", [])])

    if (project / "package-lock.json").is_file():
        run(["npm", "ci", "--no-audit", "--no-fund"], cwd=project)

    force = ["--force"] if entry.get("force") else []
    result = run([venv / "bin" / "doc0", "build", *force], cwd=project, check=False)

    assert result.returncode == 0, result.stdout[-3000:]
    build_dir = project / "dist" / "docs"
    check_pages(build_dir, entry.get("pages", {}), exact=False)
    if "crates" in entry:
        check_rustdoc(build_dir, entry["crates"], entry.get("excluded", []))
        tested = run([venv / "bin" / "doc0", "test"], cwd=project, check=False)
        assert tested.returncode == 0, tested.stdout[-3000:]
    if "typedoc" in entry:
        check_typedoc(build_dir, entry["typedoc"])


def check_typedoc(build_dir: Path, modules: list[str]) -> None:
    """
    Check that the TypeDoc pages of the package and of each of ``modules``
    exist (the module of the "." export is named after the package), carry the doc0 stylesheet, script and fonts, and that
    ``api/ts.html`` lists the package.
    """
    ts_dir = build_dir / "api" / "ts"
    index = ts_dir / "index.html"
    assert index.is_file(), "missing TypeDoc index"
    for module in modules:
        assert (ts_dir / "modules" / f"{module}.html").is_file(), f"missing TypeDoc module {module}"
    assert not (ts_dir / "modules" / ".html").exists(), "module of the . export has no name"
    assert "--doc0-bg" in (ts_dir / "assets" / "custom.css").read_text()
    assert "Back to docs" in (ts_dir / "assets" / "custom.js").read_text()
    assert 'src="assets/custom.js"' in index.read_text()
    assert (ts_dir / "assets" / "doc0-fonts" / "ibm-plex-sans-latin-400-normal.woff2").is_file()
    assert 'href="ts/index.html"' in (build_dir / "api" / "ts.html").read_text()


def check_rustdoc(build_dir: Path, crates: list[str], excluded: list[str]) -> None:
    """
    Check that the rustdoc pages of ``crates`` exist, carry the doc0
    stylesheet and are the ones ``api/rust.html`` lists; and that the
    ``excluded`` crates are nowhere.
    """
    rust_page = (build_dir / "api" / "rust.html").read_text()
    for crate in crates:
        index = build_dir / "api" / "rust" / crate / "index.html"
        assert index.is_file(), f"missing rustdoc of {crate}"
        stylesheet = re.search(r'href="([^"]*theme[^"]*\.css)"', index.read_text())
        assert stylesheet, f"{crate} does not link the extra stylesheet"
        assert "--doc0-bg" in (index.parent / stylesheet[1]).read_text()
        assert "doc0-back-link" in index.read_text()
        assert f'href="rust/{crate}/index.html"' in rust_page
    for crate in excluded:
        assert not (build_dir / "api" / "rust" / crate).exists()
        assert f"rust/{crate}/" not in rust_page


def run(
    args: list[str | Path], *, cwd: Path | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [str(arg) for arg in args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={**_clean_env(), "NO_COLOR": "1"},
        timeout=900,
    )
    if check and result.returncode:
        pytest.fail(f"{args[0]} failed:\n{result.stdout}\n{result.stderr}"[-3000:])
    result.stdout += result.stderr
    return result


def _clean_env() -> dict[str, str]:
    # Don't let the test runner's virtualenv or import path leak into the
    # project's.
    return {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
