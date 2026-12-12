"""
TypeScript libraries (``package.json``), through the public API:
``Doc0.load`` and its methods, and the adapter ``Doc0.adapter`` holds.

Nothing here needs node: a stand-in ``typedoc`` (and ``node``) records the
commands doc0 runs. The real TypeDoc build is in the slow corpus
(``tests/test_corpus.py``, project ``ts-lib``).
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

import pytest

from doc0 import Doc0
from doc0.base import detect_adapter
from doc0.errors import Doc0Error
from doc0.python import PythonAdapter
from doc0.typescript import TypeScriptAdapter

from conftest import make_pyproject_toml, write


def make_package(root: Path, *, tsconfig: bool = True, **fields: Any) -> Path:
    """A TypeScript package at ``root``; ``fields`` override ``package.json``."""
    manifest: dict[str, Any] = {"name": "mylib", "version": "1.2.3", **fields}
    manifest = {key: value for key, value in manifest.items() if value is not None}
    write(root / "package.json", json.dumps(manifest))
    if tsconfig:
        write(root / "tsconfig.json", "{}")
    return root


FAKE_TYPEDOC = """\
#!/bin/sh
# Stand-in for typedoc: records the call and writes a page.
echo "$@" >> "$CALLS"
echo "PWD=$PWD" >> "$CALLS.env"
echo "NODE_OPTIONS=$NODE_OPTIONS" >> "$CALLS.env"
while [ $# -gt 0 ]; do
  if [ "$1" = --out ]; then rm -rf "$2"; mkdir -p "$2/assets"; echo "<p>fresh</p>" > "$2/index.html"; fi
  shift
done
exit "${FAKE_STATUS:-0}"
"""


@pytest.fixture
def fake_typedoc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """
    Put a stand-in ``node`` first in PATH. The project has to install the
    stand-in ``typedoc`` itself: see ``install_typedoc``. Returns the file
    of recorded calls.
    """
    bin_dir = tmp_path / "fake-bin"
    node = write(bin_dir / "node", "#!/bin/sh\n")
    node.chmod(node.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "calls.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CALLS", str(calls))
    return calls


def install_typedoc(root: Path) -> None:
    """The stand-in ``typedoc``, where ``npm install`` puts the real one."""
    script = write(root / "node_modules" / ".bin" / ("typedoc.cmd" if os.name == "nt" else "typedoc"), FAKE_TYPEDOC)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def test_package_json_with_a_tsconfig_is_a_typescript_project(tmp_path):
    make_package(tmp_path)

    assert isinstance(detect_adapter(tmp_path), TypeScriptAdapter)


@pytest.mark.parametrize("field", ["types", "typings"])
def test_package_json_with_a_types_field_is_a_typescript_project(tmp_path, field):
    make_package(tmp_path, tsconfig=False, **{field: "./dist/index.d.ts"})

    assert isinstance(detect_adapter(tmp_path), TypeScriptAdapter)


def test_package_json_alone_is_not_a_typescript_project(tmp_path):
    make_package(tmp_path, tsconfig=False)

    with pytest.raises(Doc0Error, match=r"pyproject\.toml.*Cargo\.toml.*package\.json"):
        Doc0.load(tmp_path)


def test_a_project_without_a_manifest_lists_the_three_supported_ones(tmp_path):
    with pytest.raises(Doc0Error, match=r"pyproject\.toml.*Cargo\.toml.*package\.json"):
        Doc0.load(tmp_path)


def test_an_invalid_package_json_is_not_a_project(tmp_path, caplog):
    write(tmp_path / "package.json", "{")
    write(tmp_path / "tsconfig.json", "{}")

    with pytest.raises(Doc0Error):
        Doc0.load(tmp_path)

    assert "package.json" in caplog.text


def test_pyproject_wins_over_package_json(tmp_path):
    make_pyproject_toml(tmp_path)
    make_package(tmp_path)
    write(tmp_path / "src" / "mypkg" / "__init__.py", '"""Doc."""\n')

    assert isinstance(detect_adapter(tmp_path), PythonAdapter)


def test_cargo_toml_wins_over_package_json(tmp_path):
    write(tmp_path / "Cargo.toml", '[package]\nname = "c"\nversion = "0.1.0"\n')
    make_package(tmp_path)

    assert type(detect_adapter(tmp_path)).__name__ == "CargoAdapter"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_config_reads_the_doc_zero_object(tmp_path):
    make_package(tmp_path, **{"doc-zero": {"theme": "doc0"}})

    config = Doc0.load(tmp_path).adapter.config()

    assert config.values == {"theme": "doc0"}
    assert config.table == '"doc-zero"'
    assert config.file == "package.json"
    assert Doc0.load(tmp_path).theme == "doc0"


def test_config_is_empty_without_the_key(tmp_path):
    make_package(tmp_path)

    assert Doc0.load(tmp_path).adapter.config().values == {}


@pytest.mark.parametrize("value", ["doc0", ["a"], 3])
def test_config_ignores_a_value_that_is_not_an_object(tmp_path, caplog, value):
    make_package(tmp_path, **{"doc-zero": value})

    assert Doc0.load(tmp_path).adapter.config().values == {}
    assert "doc-zero" in caplog.text


def test_config_never_raises_on_an_invalid_package_json(tmp_path, caplog):
    make_package(tmp_path)
    adapter = detect_adapter(tmp_path)
    write(tmp_path / "package.json", "{ nope")

    assert adapter.config().values == {}
    assert "package.json" in caplog.text


def test_config_of_a_package_json_that_went_missing_is_empty_and_quiet(tmp_path, caplog):
    make_package(tmp_path)
    adapter = detect_adapter(tmp_path)
    (tmp_path / "package.json").unlink()

    assert adapter.config().values == {}
    assert caplog.text == ""


def test_config_of_a_package_json_that_is_not_an_object_is_empty(tmp_path, caplog):
    make_package(tmp_path)
    adapter = detect_adapter(tmp_path)
    write(tmp_path / "package.json", "[1]")

    assert adapter.config().values == {}
    assert "expected an object" in caplog.text


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def test_metadata_of_a_package(tmp_path):
    make_package(
        tmp_path,
        author="Ada Lovelace <ada@example.com> (https://ada.example)",
        contributors=["Bob <bob@example.com>", {"name": "Carol", "email": "carol@example.com"}],
        homepage="https://mylib.example",
        repository={"type": "git", "url": "git+https://github.com/me/mylib.git"},
        bugs={"url": "https://github.com/me/mylib/issues"},
    )

    metadata = Doc0.load(tmp_path).adapter.metadata()

    assert (metadata.name, metadata.version, metadata.root) == ("mylib", "1.2.3", tmp_path)
    assert [tuple(author) for author in metadata.authors] == [
        ("Ada Lovelace", "ada@example.com"),
        ("Bob", "bob@example.com"),
        ("Carol", "carol@example.com"),
    ]
    assert metadata.readme is None
    assert metadata.links == (
        ("Homepage", "https://mylib.example"),
        ("Repository", "https://github.com/me/mylib"),
        ("Issues", "https://github.com/me/mylib/issues"),
    )
    assert not metadata.read_installed_version


def test_author_as_an_object(tmp_path):
    make_package(tmp_path, author={"name": "Ada", "email": "ada@example.com", "url": "https://x"})

    (author,) = Doc0.load(tmp_path).adapter.metadata().authors

    assert tuple(author) == ("Ada", "ada@example.com")


@pytest.mark.parametrize(
    "author, expected",
    [
        ("Ada", ("Ada", None)),
        ("<ada@example.com>", (None, "ada@example.com")),
        ("Ada (https://ada.example)", ("Ada", None)),
    ],
)
def test_author_string_parts_are_optional(tmp_path, author, expected):
    make_package(tmp_path, author=author)

    (found,) = Doc0.load(tmp_path).adapter.metadata().authors

    assert tuple(found) == expected


@pytest.mark.parametrize("author", ["", 3, {}, {"url": "https://x"}, None])
def test_an_author_without_name_or_email_is_skipped(tmp_path, author):
    make_package(tmp_path, author=author, contributors="Bob")

    assert Doc0.load(tmp_path).adapter.metadata().authors == ()


@pytest.mark.parametrize(
    "repository",
    [
        "git+https://github.com/me/mylib.git",
        "https://github.com/me/mylib.git",
        "https://github.com/me/mylib",
        "git://github.com/me/mylib.git",
        "git+ssh://git@github.com/me/mylib.git",
        "git@github.com:me/mylib.git",
        "github:me/mylib",
        "me/mylib",
        "git+ssh://git@github.com:me/mylib.git",
        "git+https://github.com/me/mylib.git#readme",
        "https://github.com/me/mylib#readme",
        {"type": "git", "url": "git+https://github.com/me/mylib.git"},
    ],
)
def test_repository_is_normalized_to_an_https_url(tmp_path, repository):
    make_package(tmp_path, repository=repository)

    metadata = Doc0.load(tmp_path).adapter.metadata()

    assert metadata.links == (("Repository", "https://github.com/me/mylib"),)


@pytest.mark.parametrize(
    "repository, expected",
    [
        ("gitlab:me/mylib", "https://gitlab.com/me/mylib"),
        ("bitbucket:me/mylib", "https://bitbucket.org/me/mylib"),
        ("git@gitlab.com:me/mylib.git", "https://gitlab.com/me/mylib"),
        ("http://example.com/me/mylib.git#main", "http://example.com/me/mylib"),
    ],
)
def test_repository_of_other_hosts(tmp_path, repository, expected):
    make_package(tmp_path, repository=repository)

    assert Doc0.load(tmp_path).adapter.metadata().links == (("Repository", expected),)


@pytest.mark.parametrize("url", ["file:///x/y", "mailto:me@example.com", "not a url", "ftp://x/y"])
def test_a_link_that_is_not_http_is_left_out(tmp_path, url):
    make_package(tmp_path, repository=url, homepage=url, bugs=url)

    assert Doc0.load(tmp_path).adapter.metadata().links == ()


def test_bugs_as_a_string(tmp_path):
    make_package(tmp_path, bugs="https://example.com/issues")

    assert Doc0.load(tmp_path).adapter.metadata().links == (("Issues", "https://example.com/issues"),)


def test_a_url_repeated_in_the_links_is_listed_once(tmp_path):
    make_package(
        tmp_path, homepage="https://github.com/me/mylib", repository="github:me/mylib"
    )

    assert Doc0.load(tmp_path).adapter.metadata().links == (
        ("Homepage", "https://github.com/me/mylib"),
    )


def test_metadata_values_of_the_wrong_type_are_none(tmp_path):
    make_package(tmp_path, name=1, version=2, homepage=3, repository=4, bugs={"email": "x"})

    metadata = Doc0.load(tmp_path).adapter.metadata()

    assert (metadata.name, metadata.version, metadata.links) == (None, None, ())


@pytest.mark.parametrize("workspaces", [["packages/*"], {"packages": ["packages/*"]}])
def test_workspaces_are_not_supported(tmp_path, workspaces):
    make_package(tmp_path, workspaces=workspaces)

    with pytest.raises(Doc0Error, match=r"workspaces.*not supported"):
        Doc0.load(tmp_path).generate()


def test_test_also_refuses_workspaces(tmp_path):
    make_package(tmp_path, workspaces=["packages/*"])

    with pytest.raises(Doc0Error, match="workspaces"):
        Doc0.load(tmp_path).test()


def test_the_package_readme_is_the_home_page(tmp_path):
    make_package(tmp_path)
    write(tmp_path / "README.md", "# mylib\n\nHello from the package.\n")

    tree = Doc0.load(tmp_path).generate()

    assert "Hello from the package." in tree.files[tmp_path / "docs" / "_readme.md"].content


# ---------------------------------------------------------------------------
# Generated files
# ---------------------------------------------------------------------------


def test_generate_makes_a_page_that_links_the_typedoc_output(tmp_path):
    make_package(
        tmp_path,
        description="The *best* lib.",
        exports={".": "./dist/index.js", "./server": "./dist/server.js", "./package.json": "./package.json"},
    )

    tree = Doc0.load(tmp_path, theme="doc0").generate()

    page = tree.files[tmp_path / "docs" / "api" / "ts.rst"].content
    assert "TypeScript API\n==============" in page
    assert ":class: doc0-summary" in page
    assert "* - `mylib <ts/index.html>`__\n     - ``package``\n     - 1.2.3\n     - The \\*best\\* lib." in page
    assert page.index("- ``mylib``") < page.index("- ``mylib/server``") < page.index("- ``mylib/package.json``")
    assert "- ``mylib/server``" in page
    assert "index.html>`__" in page and "server.html" not in page
    assert tmp_path / "docs" / "api" / "_index.rst" not in tree.files
    assert "   api/ts\n" in tree.files[tmp_path / "docs" / "index.rst"].content
    assert tree.owned_dirs == {tmp_path / "docs" / "api": ()}


def test_the_page_is_a_plain_table_under_other_themes(tmp_path):
    make_package(tmp_path)

    page = Doc0.load(tmp_path, theme="default").generate().files[tmp_path / "docs" / "api" / "ts.rst"].content

    assert ".. list-table::" in page and "doc0-summary" not in page


def test_the_page_has_no_entry_points_list_without_subpaths(tmp_path):
    make_package(tmp_path, exports={"import": "./dist/index.js", "types": "./dist/index.d.ts"})

    page = Doc0.load(tmp_path).generate().files[tmp_path / "docs" / "api" / "ts.rst"].content

    assert "Entry points" not in page


def test_a_package_without_a_name_is_named_by_its_directory(tmp_path):
    root = make_package(tmp_path / "some-dir", name=None)

    tree = Doc0.load(root).generate()

    assert "`some-dir <ts/index.html>`__" in tree.files[root / "docs" / "api" / "ts.rst"].content


def test_conf_shows_the_package_in_the_navigation(tmp_path):
    make_package(tmp_path, name="@acme/mylib")

    conf = Doc0.load(tmp_path, theme="doc0").generate().files[tmp_path / "docs" / "conf.py"].content

    assert "'doc0_api_title': 'Package'" in conf
    assert "'doc0_external': [['@acme/mylib', 'api/ts/index.html']]" in conf
    assert "importlib.metadata" not in conf
    assert "sys.path" not in conf


@pytest.mark.parametrize(
    "lockfiles, commands",
    [
        (["package-lock.json"], ["npm ci"]),
        (["pnpm-lock.yaml"], ["npm install -g pnpm", "pnpm install --frozen-lockfile"]),
        (
            ["yarn.lock"],
            ["npm install -g corepack", "corepack enable", "yarn install --frozen-lockfile"],
        ),
        (
            ["yarn.lock", ".yarnrc.yml"],
            ["npm install -g corepack", "corepack enable", "yarn install --immutable"],
        ),
        (["package-lock.json", "pnpm-lock.yaml", "yarn.lock"], ["npm ci"]),
        (["pnpm-lock.yaml", "yarn.lock"], ["npm install -g pnpm", "pnpm install --frozen-lockfile"]),
    ],
)
def test_read_the_docs_installs_the_dependencies_the_way_the_lockfile_says(
    tmp_path, lockfiles, commands
):
    make_package(tmp_path)
    for name in lockfiles:
        write(tmp_path / name, "")

    config = Doc0.load(tmp_path).generate().files[tmp_path / ".readthedocs.yml"].content

    assert 'nodejs: "latest"' in config
    assert "pip install -r docs/requirements.txt\n" in config
    assert "pip install -r docs/requirements.txt ." not in config
    install = re.search(r"requirements\.txt\n((?:    - .*\n)*?)    - python -P", config)
    assert install
    assert re.findall(r"- (.*)", install[1]) == commands
    assert "npx" not in config


def test_without_a_lockfile_read_the_docs_runs_npm_install_and_generate_warns(tmp_path, caplog):
    make_package(tmp_path)

    config = Doc0.load(tmp_path).generate().files[tmp_path / ".readthedocs.yml"].content

    assert "    - npm install\n" in config
    assert "not reproducible" in caplog.text


@pytest.mark.parametrize("name", [".readthedocs.yml", ".readthedocs.yaml"])
def test_no_lockfile_warning_when_the_project_has_its_own_read_the_docs_config(tmp_path, caplog, name):
    make_package(tmp_path)
    write(tmp_path / name, "version: 2\n")

    Doc0.load(tmp_path).generate()

    assert "reproducible" not in caplog.text


def test_with_a_lockfile_generate_does_not_warn(tmp_path, caplog):
    make_package(tmp_path)
    write(tmp_path / "package-lock.json", "{}")

    Doc0.load(tmp_path).generate()

    assert "reproducible" not in caplog.text


# ---------------------------------------------------------------------------
# Watch and test
# ---------------------------------------------------------------------------


def test_watch_lists_the_manifest_the_tsconfig_and_the_sources(tmp_path):
    make_package(tmp_path)
    (tmp_path / "src").mkdir()

    watch = Doc0.load(tmp_path).adapter.watch()

    assert watch.paths == [tmp_path / "package.json", tmp_path / "tsconfig.json", tmp_path / "src"]
    assert watch.post_build
    for ignored in ("node_modules", ".git", "dist"):
        assert re.search(watch.ignore, f"{tmp_path}/{ignored}/x.js")
    assert not re.search(watch.ignore, f"{tmp_path}/src/x.ts")


def test_watch_without_src_or_tsconfig_watches_the_root(tmp_path):
    make_package(tmp_path, tsconfig=False, types="index.d.ts")

    assert Doc0.load(tmp_path).adapter.watch().paths == [tmp_path / "package.json", tmp_path]


def test_test_warns_that_there_are_no_doctests_and_passes(tmp_path, caplog):
    make_package(tmp_path)

    assert Doc0.load(tmp_path).test() == 0
    assert "no doctests" in caplog.text


# ---------------------------------------------------------------------------
# The post-build step
# ---------------------------------------------------------------------------


def test_post_build_runs_the_typedoc_of_the_project_with_the_doc0_look(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path)
    stale = doc.build_dir / "api" / "ts" / "stale.html"
    write(stale, "old")

    assert doc.adapter.post_build(doc.build_dir) == 0

    (call,) = fake_typedoc.read_text().splitlines()
    cache = tmp_path / "node_modules" / ".cache" / "doc0"
    assert call == (
        f"--out {doc.build_dir / 'api' / 'ts'} --cleanOutputDir --sort source-order "
        f"--customCss {cache / 'typedoc.css'} --customJs {cache / 'back-link.js'}"
    )
    assert f"PWD={tmp_path}" in fake_typedoc.with_name("calls.txt.env").read_text()
    assert (doc.build_dir / "api" / "ts" / "index.html").read_text() == "<p>fresh</p>\n"


def test_post_build_adds_the_root_module_plugin_without_replacing_project_plugins(
    tmp_path, fake_typedoc, monkeypatch
):
    """
    The plugin that names the module of the "." export reaches TypeDoc
    through NODE_OPTIONS, not through --plugin, which would replace the
    plugins of the project's typedoc.json.
    """
    make_package(tmp_path)
    install_typedoc(tmp_path)
    monkeypatch.setenv("NODE_OPTIONS", "--no-warnings")
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    cache = tmp_path / "node_modules" / ".cache" / "doc0"
    assert "--plugin" not in fake_typedoc.read_text()
    env = fake_typedoc.with_name("calls.txt.env").read_text()
    assert f"NODE_OPTIONS=--no-warnings --import={(cache / 'preload.mjs').as_uri()}" in env
    assert "EVENT_RESOLVE_END" in (cache / "rename-root.mjs").read_text()
    assert "rename-root.mjs" in (cache / "preload.mjs").read_text()


def test_post_build_adds_the_fonts_next_to_the_stylesheet(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    fonts = doc.build_dir / "api" / "ts" / "assets" / "doc0-fonts"
    assert (fonts / "ibm-plex-sans-latin-400-normal.woff2").is_file()
    css = (tmp_path / "node_modules" / ".cache" / "doc0" / "typedoc.css").read_text()
    assert 'url("doc0-fonts/ibm-plex-sans-latin-400-normal.woff2")' in css


def test_the_stylesheet_has_the_light_and_dark_palette_and_maps_it(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    css = (tmp_path / "node_modules" / ".cache" / "doc0" / "typedoc.css").read_text()
    assert "--doc0-bg:" in css and '[data-theme="dark"]' in css
    assert "--color-background: var(--doc0-bg)" in css
    assert "--color-text: var(--doc0-fg)" in css
    # TypeDoc follows the system with data-theme="os": the palette must match it.
    assert ":root:not([data-theme]) {" not in css
    assert ':root:not([data-theme="light"]):not([data-theme="dark"]) {' in css


def test_the_back_link_goes_to_the_site_root_from_any_page(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    script = (tmp_path / "node_modules" / ".cache" / "doc0" / "back-link.js").read_text()
    assert "Back to docs" in script
    assert "dataset.base" in script and "../../index.html" in script
    assert '".site-menu"' in script


def test_post_build_passes_strict_to_typedoc(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path, strict=True)

    doc.adapter.post_build(doc.build_dir)

    assert fake_typedoc.read_text().strip().endswith("--treatWarningsAsErrors")


def test_post_build_is_not_strict_by_default(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    assert "--treatWarningsAsErrors" not in fake_typedoc.read_text()


def test_post_build_returns_the_failure_of_typedoc_and_adds_no_fonts(tmp_path, fake_typedoc, monkeypatch):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    monkeypatch.setenv("FAKE_STATUS", "3")
    doc = Doc0.load(tmp_path)

    assert doc.adapter.post_build(doc.build_dir) == 3
    assert not (doc.build_dir / "api" / "ts" / "assets" / "doc0-fonts").exists()


def test_post_build_twice_works(tmp_path, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    doc = Doc0.load(tmp_path)

    assert doc.adapter.post_build(doc.build_dir) == 0
    assert doc.adapter.post_build(doc.build_dir) == 0

    assert len(fake_typedoc.read_text().splitlines()) == 2


@pytest.mark.parametrize(
    "lockfile, command",
    [
        ("package-lock.json", "npm ci"),
        ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
        ("yarn.lock", "yarn install --frozen-lockfile"),
        ("yarn.lock+.yarnrc.yml", "yarn install --immutable"),
        (None, "npm install"),
    ],
)
def test_post_build_without_typedoc_says_how_to_install_it(tmp_path, fake_typedoc, lockfile, command):
    make_package(tmp_path)
    for name in (lockfile or "").split("+"):
        if name:
            write(tmp_path / name, "")
    doc = Doc0.load(tmp_path)

    with pytest.raises(Doc0Error) as error:
        doc.adapter.post_build(doc.build_dir)

    message = str(error.value)
    assert "typedoc" in message and "devDependencies" in message and f"`{command}`" in message
    assert not fake_typedoc.exists()


def test_post_build_without_node_links_the_install_page(tmp_path, monkeypatch):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    doc = Doc0.load(tmp_path)

    with pytest.raises(Doc0Error, match=r"node not found.*https://nodejs\.org"):
        doc.adapter.post_build(doc.build_dir)


def test_build_runs_typedoc_after_sphinx(tmp_path, fake_sphinx, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)

    assert Doc0.load(tmp_path).build() == 0

    assert len(fake_sphinx["build"].calls) == 1
    assert fake_typedoc.read_text().startswith("--out ")


def test_a_strict_build_makes_typedoc_treat_warnings_as_errors(tmp_path, fake_sphinx, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)

    assert Doc0.load(tmp_path, strict=True).build() == 0

    assert "--treatWarningsAsErrors" in fake_typedoc.read_text()


def test_build_does_not_run_typedoc_when_sphinx_fails(tmp_path, fake_sphinx, fake_typedoc):
    make_package(tmp_path)
    install_typedoc(tmp_path)
    fake_sphinx["build"].returncode = 2

    assert Doc0.load(tmp_path).build() == 2
    assert not fake_typedoc.exists()


def test_the_post_build_command_passes_strict_on(tmp_path, fake_typedoc):
    from typer.testing import CliRunner

    from doc0.cli import app

    make_package(tmp_path)
    install_typedoc(tmp_path)

    assert CliRunner().invoke(app, ["post-build", "--root", str(tmp_path)]).exit_code == 0
    assert "--treatWarningsAsErrors" not in fake_typedoc.read_text()
    assert CliRunner().invoke(app, ["post-build", "--strict", "--root", str(tmp_path)]).exit_code == 0
    assert "--treatWarningsAsErrors" in fake_typedoc.read_text().splitlines()[-1]


def test_serve_strict_makes_the_post_build_command_strict(tmp_path, fake_sphinx):
    make_package(tmp_path)

    Doc0.load(tmp_path, strict=True).serve()

    (call,) = fake_sphinx["serve"].calls
    assert call[call.index("--post-build") + 1].endswith("--strict")


def test_serve_without_strict_leaves_the_post_build_command_alone(tmp_path, fake_sphinx):
    make_package(tmp_path)

    Doc0.load(tmp_path).serve()

    (call,) = fake_sphinx["serve"].calls
    assert "--strict" not in call[call.index("--post-build") + 1]


def test_serve_runs_typedoc_after_each_sphinx_rebuild(tmp_path, fake_sphinx):
    make_package(tmp_path)
    (tmp_path / "src").mkdir()

    Doc0.load(tmp_path).serve()

    (call,) = fake_sphinx["serve"].calls
    assert "--post-build" in call
    assert "post-build" in call[call.index("--post-build") + 1]
    assert str(tmp_path / "src") in call
