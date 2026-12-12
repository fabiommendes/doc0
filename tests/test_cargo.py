"""
Rust projects (``Cargo.toml``), through the public API: ``Doc0.load`` and
its methods, and the adapter ``Doc0.adapter`` holds.

``cargo metadata --no-deps`` really runs (it is fast and needs no network),
so these tests are skipped without cargo. The ``cargo doc`` build and the
doctests of real crates are in the slow corpus (``tests/test_corpus.py``);
here a stand-in ``cargo`` records the commands doc0 runs.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import doc0.cargo
from doc0 import Doc0
from doc0.base import detect_adapter
from doc0.cargo import CargoAdapter
from doc0.errors import Doc0Error
from doc0.python import PythonAdapter

from conftest import make_pyproject_toml, write
from test_corpus import run

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo is not installed")


def make_crate(root: Path, *, name: str = "mycrate", extra: str = "", lib: bool = True) -> Path:
    """A package with a library (or only a binary) at ``root``."""
    write(
        root / "Cargo.toml",
        f"""\
        [package]
        name = "{name}"
        version = "1.2.3"
        edition = "2021"
        {extra}
        """,
    )
    if lib:
        write(root / "src" / "lib.rs", "//! A crate.\n")
    else:
        write(root / "src" / "main.rs", "fn main() {}\n")
    return root


def make_workspace(root: Path, *, metadata: str = "") -> Path:
    """
    A virtual workspace: ``alpha`` and ``beta`` (libraries, the second one
    private), ``tool`` (a binary) and ``macros`` (a proc-macro).
    """
    write(
        root / "Cargo.toml",
        f"""\
        [workspace]
        members = ["alpha", "beta", "tool", "macros"]
        resolver = "2"
        {metadata}
        """,
    )
    make_crate(root / "alpha", name="alpha-lib", extra='description = "The *first* one."')
    make_crate(root / "beta", name="beta", extra="publish = false")
    make_crate(root / "tool", name="tool", lib=False)
    make_crate(root / "macros", name="macros", extra="[lib]\nproc-macro = true")
    return root


FAKE_CARGO = """\
#!/bin/sh
# Stand-in for cargo: `metadata` is the real one, the rest is recorded.
if [ "$1" = metadata ]; then echo metadata >> "$CALLS.metadata"; exec "$REAL_CARGO" "$@"; fi
echo "$@" >> "$CALLS"
if [ "$1" = doc ]; then
  echo "RUSTDOCFLAGS=$RUSTDOCFLAGS CARGO_TARGET_DIR=$CARGO_TARGET_DIR" >> "$CALLS.env"
  while [ $# -gt 0 ]; do
    if [ "$1" = --target-dir ]; then mkdir -p "$2/doc/alpha_lib"; echo "<p>fresh</p>" > "$2/doc/alpha_lib/index.html"; fi
    shift
  done
fi
exit "${FAKE_STATUS:-0}"
"""


@pytest.fixture
def fake_cargo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a stand-in ``cargo`` first in PATH. Returns the file of recorded calls."""
    real = shutil.which("cargo")
    if real is None:
        pytest.skip("cargo is not installed")
    bin_dir = tmp_path / "fake-bin"
    script = write(bin_dir / "cargo", FAKE_CARGO)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "calls.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("REAL_CARGO", real)
    monkeypatch.setenv("CALLS", str(calls))
    return calls


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def test_cargo_toml_with_a_package_is_a_cargo_project(tmp_path):
    make_crate(tmp_path)

    assert isinstance(detect_adapter(tmp_path), CargoAdapter)


def test_cargo_toml_with_a_workspace_is_a_cargo_project(tmp_path):
    write(tmp_path / "Cargo.toml", "[workspace]\nmembers = []\n")

    assert isinstance(Doc0.load(tmp_path).adapter, CargoAdapter)


def test_pyproject_wins_over_cargo_toml(tmp_path):
    """A maturin project is a Python project."""
    make_pyproject_toml(tmp_path)
    make_crate(tmp_path / "rust")
    make_crate(tmp_path)

    assert isinstance(detect_adapter(tmp_path), PythonAdapter)


@pytest.mark.parametrize("manifest", [None, "[profile.release]\nlto = true\n", "[package\n"])
def test_a_cargo_toml_without_package_or_workspace_is_not_a_project(tmp_path, manifest):
    if manifest is not None:
        write(tmp_path / "Cargo.toml", manifest)

    with pytest.raises(Doc0Error, match=r"pyproject\.toml.*Cargo\.toml"):
        Doc0.load(tmp_path)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_config_reads_the_package_table(tmp_path):
    make_crate(tmp_path, extra='[package.metadata.doc-zero]\ntheme = "doc0"')

    config = Doc0.load(tmp_path).adapter.config()

    assert config.values == {"theme": "doc0"}
    assert (config.table, config.file) == ("[package.metadata.doc-zero]", "Cargo.toml")
    assert Doc0.load(tmp_path).theme == "doc0"


def test_config_reads_the_workspace_table_of_a_virtual_workspace(tmp_path):
    make_workspace(tmp_path, metadata='[workspace.metadata.doc-zero]\nname = "Mine"')

    config = CargoAdapter(tmp_path).config()

    assert config.values == {"name": "Mine"}
    assert config.table == "[workspace.metadata.doc-zero]"
    assert config.describe("theme") == "[workspace.metadata.doc-zero] theme in Cargo.toml"


def test_config_is_empty_without_the_table(tmp_path):
    make_crate(tmp_path)

    assert CargoAdapter(tmp_path).config().values == {}


def test_config_ignores_a_table_that_is_not_a_table(tmp_path, caplog):
    make_crate(tmp_path, extra='[package.metadata]\ndoc-zero = "x"')

    assert CargoAdapter(tmp_path).config().values == {}
    assert "expected a table" in caplog.text


def test_config_never_raises_on_an_invalid_manifest(tmp_path, caplog):
    write(tmp_path / "Cargo.toml", "[package\n")

    config = CargoAdapter(tmp_path).config()

    assert config.values == {}
    assert "Cargo.toml" in caplog.text


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


@needs_cargo
def test_metadata_of_a_package(tmp_path):
    make_crate(
        tmp_path,
        extra="""\
        authors = ["Ada Lovelace <ada@example.com>", "Grace", "<anon@example.com>"]
        homepage = "https://example.com"
        repository = "https://example.com/repo"
        documentation = "https://example.com"
        readme = "docs/README.md"
        """,
    )

    metadata = Doc0.load(tmp_path).adapter.metadata()

    assert (metadata.name, metadata.version) == ("mycrate", "1.2.3")
    assert [tuple(author) for author in metadata.authors] == [
        ("Ada Lovelace", "ada@example.com"),
        ("Grace", None),
        (None, "anon@example.com"),
    ]
    assert metadata.readme == tmp_path / "docs" / "README.md"
    # The documentation URL repeats the homepage: listed once.
    assert metadata.links == (
        ("Homepage", "https://example.com"),
        ("Repository", "https://example.com/repo"),
    )
    assert not metadata.read_installed_version


@needs_cargo
def test_metadata_keeps_an_author_that_is_not_name_and_email_as_the_name(tmp_path):
    make_crate(tmp_path, extra='authors = ["The <Team"]')

    (author,) = CargoAdapter(tmp_path).metadata().authors

    assert tuple(author) == ("The <Team", None)


@needs_cargo
def test_metadata_ignores_a_readme_that_is_not_markdown(tmp_path):
    make_crate(tmp_path, extra='readme = "README.rst"')

    assert CargoAdapter(tmp_path).metadata().readme is None


@needs_cargo
def test_metadata_of_a_package_without_optional_fields(tmp_path):
    make_crate(tmp_path)

    metadata = CargoAdapter(tmp_path).metadata()

    assert (metadata.authors, metadata.links, metadata.readme) == ((), (), None)


@needs_cargo
def test_metadata_resolves_what_the_package_inherits_from_its_workspace(tmp_path):
    write(
        tmp_path / "Cargo.toml",
        """\
        [workspace]
        members = ["."]

        [workspace.package]
        version = "9.9.9"
        authors = ["Inherited <inh@example.com>"]

        [package]
        name = "inheriting"
        version.workspace = true
        authors.workspace = true
        edition = "2021"
        """,
    )
    write(tmp_path / "src" / "lib.rs", "")

    metadata = CargoAdapter(tmp_path).metadata()

    assert metadata.version == "9.9.9"
    assert metadata.authors[0].email == "inh@example.com"


@needs_cargo
def test_virtual_workspace_is_named_by_the_doc0_table(tmp_path):
    make_workspace(tmp_path, metadata='[workspace.metadata.doc-zero]\nname = "Greek"')

    metadata = Doc0.load(tmp_path).adapter.metadata()

    assert (metadata.name, metadata.version) == ("Greek", None)
    assert (metadata.authors, metadata.links, metadata.readme) == ((), (), None)


@needs_cargo
def test_virtual_workspace_without_a_name_is_named_by_its_directory(tmp_path):
    make_workspace(tmp_path / "my-workspace")

    assert CargoAdapter(tmp_path / "my-workspace").metadata().name == "my-workspace"


@needs_cargo
def test_virtual_workspace_ignores_a_name_that_is_not_a_string(tmp_path):
    make_workspace(tmp_path / "ws", metadata="[workspace.metadata.doc-zero]\nname = 3")

    assert CargoAdapter(tmp_path / "ws").metadata().name == "ws"


@needs_cargo
def test_the_root_package_of_a_workspace_is_the_one_at_the_root(tmp_path):
    write(
        tmp_path / "Cargo.toml",
        '[package]\nname = "rootpkg"\nversion = "0.5.0"\nedition = "2021"\n'
        '[workspace]\nmembers = ["member"]\n',
    )
    write(tmp_path / "src" / "lib.rs", "")
    make_crate(tmp_path / "member", name="member")

    adapter = CargoAdapter(tmp_path)

    assert (adapter.metadata().name, adapter.metadata().version) == ("rootpkg", "0.5.0")
    assert {crate.package for crate in adapter.crates()} == {"rootpkg", "member"}


def test_cargo_metadata_runs_once(tmp_path, fake_cargo):
    make_crate(tmp_path)
    adapter = CargoAdapter(tmp_path)

    adapter.metadata()
    adapter.crates()
    adapter.watch()

    assert fake_cargo.with_name("calls.txt.metadata").read_text() == "metadata\n"


@needs_cargo
def test_cargo_metadata_failure_is_a_short_doc0_error_with_the_cargo_message(tmp_path):
    write(tmp_path / "Cargo.toml", '[package]\nversion = "0.1.0"\n')
    write(tmp_path / "src" / "lib.rs", "")

    with pytest.raises(Doc0Error, match="cargo metadata failed") as error:
        CargoAdapter(tmp_path).metadata()

    assert "name" in str(error.value)  # what cargo says: the package has no name


def test_a_missing_cargo_is_a_short_doc0_error(tmp_path, monkeypatch):
    make_crate(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    adapter = Doc0.load(tmp_path).adapter

    for action in (adapter.metadata, lambda: adapter.test(strict=False)):
        with pytest.raises(Doc0Error, match="cargo not found"):
            action()


# ---------------------------------------------------------------------------
# Documented crates
# ---------------------------------------------------------------------------


@needs_cargo
def test_documented_crates_are_the_public_libraries_in_workspace_order(tmp_path):
    make_workspace(tmp_path)

    crates = CargoAdapter(tmp_path).crates()

    # beta is publish = false and tool has no library.
    assert [(crate.package, crate.name) for crate in crates] == [
        ("alpha-lib", "alpha_lib"),
        ("macros", "macros"),
    ]
    assert crates[0].description == "The *first* one."
    assert crates[0].path == tmp_path / "alpha"


@needs_cargo
def test_a_package_that_publishes_to_a_registry_is_documented(tmp_path):
    make_crate(tmp_path, extra='publish = ["my-registry"]')

    assert [crate.package for crate in CargoAdapter(tmp_path).crates()] == ["mycrate"]


@needs_cargo
def test_without_documented_crates_the_site_has_only_the_guides(tmp_path, caplog):
    make_crate(tmp_path, lib=False)

    tree = Doc0.load(tmp_path).generate()

    assert "No crate with a library" in caplog.text
    assert not [path for path in tree.files if path.parent.name == "api"]
    assert "api/" not in tree.files[tmp_path / "docs" / "index.rst"].content
    assert "doc0_external" not in tree.files[tmp_path / "docs" / "conf.py"].content


# ---------------------------------------------------------------------------
# Generated files
# ---------------------------------------------------------------------------


@needs_cargo
def test_generate_makes_a_rust_page_that_links_each_crate(tmp_path):
    make_workspace(tmp_path, metadata='[workspace.metadata.doc-zero]\nname = "Greek"')

    tree = Doc0.load(tmp_path, theme="doc0").generate()

    page = tree.files[tmp_path / "docs" / "api" / "rust.rst"].content
    assert "Rust API\n========" in page
    assert ":class: doc0-summary" in page
    assert "* - `alpha_lib <rust/alpha_lib/index.html>`__\n     - ``crate``\n     - 1.2.3\n     - The \\*first\\* one." in page
    assert "* - `macros <rust/macros/index.html>`__\n     - ``crate``" in page
    assert "beta" not in page
    assert tmp_path / "docs" / "api" / "_index.rst" not in tree.files
    assert "   api/rust\n" in tree.files[tmp_path / "docs" / "index.rst"].content
    conf = tree.files[tmp_path / "docs" / "conf.py"].content
    assert "project = 'Greek'" in conf
    assert "'doc0_external': [['alpha_lib', 'api/rust/alpha_lib/index.html'], ['macros', 'api/rust/macros/index.html']]" in conf
    assert tree.owned_dirs == {tmp_path / "docs" / "api": ()}


@needs_cargo
def test_the_rust_page_is_a_plain_table_under_other_themes(tmp_path):
    make_workspace(tmp_path)

    tree = Doc0.load(tmp_path, theme="default").generate()

    page = tree.files[tmp_path / "docs" / "api" / "rust.rst"].content
    assert ".. list-table::" in page and "doc0-summary" not in page


@needs_cargo
def test_conf_of_a_crate_never_reads_the_installed_version(tmp_path):
    make_workspace(tmp_path)  # a virtual workspace has no version

    conf = Doc0.load(tmp_path, theme="doc0").generate().files[tmp_path / "docs" / "conf.py"]

    assert "importlib.metadata" not in conf.content
    assert "sys.path" not in conf.content


@needs_cargo
def test_read_the_docs_config_of_a_crate_builds_rust_and_does_not_install_the_project(tmp_path):
    make_crate(tmp_path)

    tree = Doc0.load(tmp_path).generate()

    config = tree.files[tmp_path / ".readthedocs.yml"].content
    assert 'rust: "latest"' in config
    assert "pip install -r docs/requirements.txt\n" in config
    assert "python -P -m doc0 build" in config


@needs_cargo
def test_the_crate_readme_is_the_home_page(tmp_path):
    make_crate(tmp_path, extra='readme = "docs/INTRO.md"')
    write(tmp_path / "docs" / "INTRO.md", "# Intro\n\nHello from the crate.\n")

    tree = Doc0.load(tmp_path).generate()

    assert "Hello from the crate." in tree.files[tmp_path / "docs" / "_readme.md"].content


# ---------------------------------------------------------------------------
# Watch, test and the post-build step
# ---------------------------------------------------------------------------


@needs_cargo
def test_watch_lists_the_crate_directories_and_ignores_target(tmp_path, caplog):
    make_workspace(tmp_path)

    watch = Doc0.load(tmp_path).adapter.watch()

    assert watch.paths[:2] == [tmp_path / "alpha", tmp_path / "macros"]
    assert re.search(watch.ignore, str(tmp_path / "alpha" / "target" / "doc0" / "x.html"))
    assert not re.search(watch.ignore, str(tmp_path / "alpha" / "src" / "lib.rs"))
    assert watch.post_build
    assert not caplog.text


def test_test_runs_the_doctests_of_the_workspace_and_returns_0_or_1(tmp_path, fake_cargo, monkeypatch):
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)

    assert doc.test() == 0
    monkeypatch.setenv("FAKE_STATUS", "101")
    assert doc.test() == 1

    assert fake_cargo.read_text().splitlines() == ["test --doc --workspace"] * 2


def test_post_build_documents_each_crate_with_the_doc0_look_and_copies_the_pages(
    tmp_path, fake_cargo
):
    make_workspace(tmp_path)
    doc = Doc0.load(tmp_path)
    stale = doc.build_dir / "api" / "rust" / "stale.html"
    write(stale, "old")

    assert doc.adapter.post_build(doc.build_dir) == 0

    (call,) = fake_cargo.read_text().splitlines()
    assert call.startswith("doc --no-deps --target-dir ")
    assert call.endswith(" -p alpha-lib -p macros")
    assert f"--target-dir {tmp_path / 'target' / 'doc0'} " in call
    # The look goes through --config (joined with the project's flags),
    # not through RUSTDOCFLAGS (which would replace them).
    assert "--config build.rustdocflags=[" in call
    assert "--extend-css" in call and "--html-before-content" in call
    assert (doc.build_dir / "api" / "rust" / "alpha_lib" / "index.html").read_text() == "<p>fresh</p>\n"
    assert not stale.exists()


def test_post_build_leaves_the_rust_environment_of_the_user_alone(tmp_path, fake_cargo, monkeypatch):
    make_crate(tmp_path)
    monkeypatch.setenv("RUSTDOCFLAGS", "--cfg docsrs")
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "elsewhere"))
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    # cargo receives the variables untouched (RUSTDOCFLAGS then wins over the
    # look of doc0, a documented limit); --target-dir wins over
    # CARGO_TARGET_DIR, so the pages still come from target/doc0.
    env = fake_cargo.with_name("calls.txt.env").read_text()
    assert env == f"RUSTDOCFLAGS=--cfg docsrs CARGO_TARGET_DIR={tmp_path / 'elsewhere'}\n"
    assert f"--target-dir {tmp_path / 'target' / 'doc0'}" in fake_cargo.read_text()
    assert (doc.build_dir / "api" / "rust" / "alpha_lib").exists()


def test_post_build_passes_the_same_flags_on_every_build(tmp_path, fake_cargo):
    """Flags that change make cargo document everything again."""
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)
    stylesheet = tmp_path / "target" / "doc0" / "assets" / "doc0.css"
    mtime = stylesheet.stat().st_mtime_ns
    doc.adapter.post_build(doc.build_dir)

    first, second = fake_cargo.read_text().splitlines()
    assert first == second
    assert stylesheet.stat().st_mtime_ns == mtime


@needs_cargo
def test_post_build_leaves_out_a_crate_a_previous_build_documented(tmp_path, fake_cargo):
    make_workspace(tmp_path)
    doc = Doc0.load(tmp_path)
    old = tmp_path / "target" / "doc0" / "doc" / "beta"
    write(old / "index.html", "old")

    doc.adapter.post_build(doc.build_dir)

    assert not (doc.build_dir / "api" / "rust" / "beta").exists()


def test_post_build_fails_clearly_when_cargo_documents_nothing(tmp_path, fake_cargo):
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    # A stand-in that never creates the pages (fake_cargo already put it
    # first on PATH).
    script = tmp_path / "fake-bin" / "cargo"
    script.write_text(FAKE_CARGO.replace('mkdir -p "$2/doc/alpha_lib";', ""))

    with pytest.raises(Doc0Error, match="produced no documentation"):
        doc.adapter.post_build(doc.build_dir)


@needs_cargo
def test_a_library_with_doc_false_is_not_documented(tmp_path):
    make_crate(tmp_path, extra="[lib]\ndoc = false")

    assert CargoAdapter(tmp_path).crates() == []


# --- the project root inside a workspace ------------------------------------


@needs_cargo
def test_a_root_inside_a_workspace_documents_only_its_own_package(tmp_path, fake_cargo):
    make_workspace(tmp_path / "ws")
    doc = Doc0.load(tmp_path / "ws" / "alpha")

    assert [crate.package for crate in doc.adapter.crates()] == ["alpha-lib"]
    assert doc.adapter.metadata().name == "alpha-lib"
    assert doc.adapter.watch().paths == [tmp_path / "ws" / "alpha"]
    assert doc.test() == 0
    assert fake_cargo.read_text() == "test --doc -p alpha-lib\n"


@needs_cargo
def test_a_workspace_root_documents_every_qualifying_member(tmp_path, fake_cargo):
    make_workspace(tmp_path)

    assert [crate.package for crate in CargoAdapter(tmp_path).crates()] == ["alpha-lib", "macros"]
    Doc0.load(tmp_path).test()
    assert fake_cargo.read_text() == "test --doc --workspace\n"


# --- the look of the rustdoc pages ------------------------------------------


def built_assets(tmp_path: Path, fake_cargo: Path) -> tuple[str, str]:
    """The stylesheet and the back bar doc0 handed to rustdoc."""
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    (call,) = fake_cargo.read_text().splitlines()
    flags = json.loads(call.split("build.rustdocflags=")[1].split(" -p")[0])
    return (
        Path(flags[flags.index("--extend-css") + 1]).read_text(),
        Path(flags[flags.index("--html-before-content") + 1]).read_text(),
    )


def test_the_rustdoc_stylesheet_has_the_light_and_dark_palette_and_maps_both(tmp_path, fake_cargo):
    css, _ = built_assets(tmp_path, fake_cargo)

    light, _, dark = css.partition('[data-theme="dark"] {')
    assert ":root {" in light and "--doc0-bg: #ffffff;" in light
    assert "--doc0-bg: #15171a;" in dark
    # The rustdoc variables, for the light and the dark theme, from the tokens.
    assert ':root[data-theme="light"]' in css and ':root[data-theme="dark"]' in css
    assert "--main-background-color: var(--doc0-bg);" in css
    # The doc0 fonts, from the folder post_build fills, next to the stylesheet.
    assert 'url("doc0-fonts/ibm-plex-sans-latin-400-normal.woff2")' in css
    assert "--font-family: var(--doc0-font-body);" in css
    assert "--font-family-code: var(--doc0-font-mono);" in css


def test_post_build_ships_the_fonts_of_the_stylesheet_next_to_the_rustdoc_pages(tmp_path, fake_cargo):
    css, _ = built_assets(tmp_path, fake_cargo)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)

    fonts = doc.build_dir / "api" / "rust" / "doc0-fonts"
    for name in re.findall(r'url\("doc0-fonts/([^"]+)"\)', css):
        assert (fonts / name).is_file(), name


def test_the_rustdoc_stylesheet_fails_loudly_without_the_palette_markers(tmp_path, monkeypatch):
    """
    Deliberate exception to the public-API rule: reaching ``rustdoc_css``
    with a broken ``doc0.css`` through ``post_build`` would need a patched
    install of the theme. The guard protects doc0's own CSS from edits that
    drop the palette markers.
    """
    import doc0.cargo
    import doc0.embed

    broken = tmp_path / "doc0.css"
    broken.write_text(":root { --doc0-bg: red; }")
    monkeypatch.setattr(doc0.embed, "THEME_CSS", broken)

    with pytest.raises(ValueError, match="palette"):
        doc0.cargo.rustdoc_css()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize(
    ("page", "root_path", "home"),
    [
        # Pages of the crate, of its modules and of rustdoc itself.
        ("https://x.org/en/latest/api/rust/mycrate/index.html", "../", "https://x.org/en/latest/index.html"),
        ("https://x.org/en/latest/api/rust/mycrate/a/b/struct.S.html", "../../../", "https://x.org/en/latest/index.html"),
        ("https://x.org/en/latest/api/rust/help.html", "./", "https://x.org/en/latest/index.html"),
        # A prefix that has api/rust/ in it.
        ("https://x.org/api/rust/proj/api/rust/c/index.html", "../", "https://x.org/api/rust/proj/index.html"),
        ("file:///home/u/proj/dist/docs/api/rust/c/index.html", "../", "file:///home/u/proj/dist/docs/index.html"),
    ],
)
def test_the_back_bar_links_to_the_site_root_from_any_page(tmp_path, fake_cargo, page, root_path, home):
    _, bar = built_assets(tmp_path, fake_cargo)
    script = bar.split("<script>")[1].split("</script>")[0]
    driver = f"""
      const link = {{ href: "" }};
      globalThis.window = {{ location: {{ href: {json.dumps(page)} }} }};
      globalThis.document = {{
        querySelector: () => ({{ getAttribute: () => {json.dumps(root_path)} }}),
        getElementById: () => link,
      }};
      {script}
      console.log(link.href);
    """

    result = subprocess.run(["node", "-e", driver], capture_output=True, text=True, check=True)

    assert result.stdout.strip() == home


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_back_link_moves_to_the_top_of_the_sidebar_once_the_page_is_parsed(tmp_path, fake_cargo):
    _, bar = built_assets(tmp_path, fake_cargo)
    script = bar.split("<script>")[2].split("</script>")[0]
    driver = f"""
      const moved = [];
      const sidebar = {{ prepend: (node) => moved.push(node) }};
      const listeners = {{}};
      globalThis.document = {{
        addEventListener: (event, callback) => {{ listeners[event] = callback; }},
        querySelector: (selector) => selector === "nav.sidebar" ? sidebar : null,
        getElementById: (id) => ({{ id }}),
      }};
      {script}
      console.log(moved.length);  // not before the page is parsed
      listeners.DOMContentLoaded();
      console.log(JSON.stringify(moved));
    """

    result = subprocess.run(["node", "-e", driver], capture_output=True, text=True, check=True)

    assert result.stdout.split() == ["0", '[{"id":"doc0-back"}]']


def test_post_build_returns_the_failure_of_cargo_and_copies_nothing(tmp_path, fake_cargo, monkeypatch):
    make_crate(tmp_path)
    monkeypatch.setenv("FAKE_STATUS", "101")
    doc = Doc0.load(tmp_path)

    assert doc.adapter.post_build(doc.build_dir) == 101
    assert not (doc.build_dir / "api" / "rust").exists()


def pages_marker(tmp_path: Path) -> Path:
    """A file in the rustdoc output dir that only survives if it is not deleted."""
    return write(tmp_path / "target" / "doc0" / "doc" / "marker.html", "kept")


def test_post_build_keeps_the_pages_when_nothing_the_pages_depend_on_changed(tmp_path, fake_cargo):
    make_workspace(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    marker = pages_marker(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    # cargo ran again (its own fingerprints skip unchanged crates) ...
    assert len(fake_cargo.read_text().splitlines()) == 2
    # ... on the pages of the first run, which the copy to the site includes.
    assert marker.read_text() == "kept"
    assert (doc.build_dir / "api" / "rust" / "marker.html").read_text() == "kept"


def test_post_build_makes_the_pages_again_when_the_documented_crates_change(tmp_path, fake_cargo):
    make_workspace(tmp_path)
    Doc0.load(tmp_path).adapter.post_build(tmp_path / "dist" / "docs")
    marker = pages_marker(tmp_path)
    write(
        tmp_path / "alpha" / "Cargo.toml",
        '[package]\nname = "alpha-lib"\nversion = "1.2.3"\nedition = "2021"\npublish = false\n',
    )
    doc = Doc0.load(tmp_path)

    doc.adapter.post_build(doc.build_dir)

    assert not marker.exists()
    assert not (doc.build_dir / "api" / "rust" / "marker.html").exists()


def test_post_build_makes_the_pages_again_when_the_stylesheet_changes(
    tmp_path, fake_cargo, monkeypatch
):
    """
    Cargo sees the path of --extend-css, not its content. Exception to the
    public-API rule: only a patched stylesheet can show the stamp depends on it.
    """
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    marker = pages_marker(tmp_path)
    monkeypatch.setattr("doc0.cargo.rustdoc_css", lambda: "/* another look */")

    doc.adapter.post_build(doc.build_dir)

    assert not marker.exists()


def test_post_build_makes_the_pages_again_when_the_back_bar_changes(tmp_path, fake_cargo, monkeypatch):
    """
    Exception to the public-API rule: only a patched stylesheet, back bar or
    doc0 version can show that the stamp depends on them.
    """
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    marker = pages_marker(tmp_path)
    other = tmp_path / "rustdoc-dir"
    shutil.copytree(Path(doc0.cargo.RUSTDOC_DIR), other)
    write(other / "back-bar.html", "<p>other bar</p>")
    monkeypatch.setattr("doc0.cargo.RUSTDOC_DIR", other)

    doc.adapter.post_build(doc.build_dir)

    assert not marker.exists()


def test_post_build_makes_the_pages_again_when_doc0_is_upgraded(tmp_path, fake_cargo, monkeypatch):
    """
    Exception to the public-API rule: only a patched stylesheet, back bar or
    doc0 version can show that the stamp depends on them.
    """
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    marker = pages_marker(tmp_path)
    monkeypatch.setattr("doc0.embed.module_version", lambda name: "99.0.0")

    doc.adapter.post_build(doc.build_dir)

    assert not marker.exists()


def test_post_build_after_a_cargo_failure_makes_the_pages_again(tmp_path, fake_cargo, monkeypatch):
    """
    Exception to the public-API rule: only a patched stylesheet, back bar or
    doc0 version can show that the stamp depends on them.
    """
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    monkeypatch.setattr("doc0.cargo.rustdoc_css", lambda: "/* another look */")
    monkeypatch.setenv("FAKE_STATUS", "101")
    assert doc.adapter.post_build(doc.build_dir) == 101
    marker = pages_marker(tmp_path)
    monkeypatch.delenv("FAKE_STATUS")
    monkeypatch.undo()

    # The failed run deleted the pages of the first look and recorded no
    # stamp: the next run must not trust what is left.
    doc.adapter.post_build(doc.build_dir)

    assert not marker.exists()


def test_post_build_recreates_missing_pages_even_with_an_unchanged_stamp(tmp_path, fake_cargo):
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    shutil.rmtree(tmp_path / "target" / "doc0" / "doc")

    assert doc.adapter.post_build(doc.build_dir) == 0
    assert (doc.build_dir / "api" / "rust" / "alpha_lib" / "index.html").is_file()


def test_watch_also_lists_the_manifests_of_the_workspace_but_not_the_sources_of_other_members(tmp_path):
    make_workspace(tmp_path)

    paths = Doc0.load(tmp_path).adapter.watch().paths

    # alpha and macros are documented (their directories); beta and tool are
    # not, so only their Cargo.toml is watched, besides the one of the root.
    assert paths == [
        tmp_path / "alpha",
        tmp_path / "macros",
        tmp_path / "Cargo.toml",
        tmp_path / "beta" / "Cargo.toml",
        tmp_path / "tool" / "Cargo.toml",
    ]


def test_watch_of_a_crate_in_a_workspace_above_it_has_no_manifest_of_the_other_members(tmp_path):
    make_workspace(tmp_path)

    paths = Doc0.load(tmp_path / "alpha").adapter.watch().paths

    assert paths == [tmp_path / "alpha"]


def test_a_second_post_build_waits_for_the_first_to_finish(tmp_path, fake_cargo):
    """
    ``doc0 build`` and the post-build command of ``doc0 serve`` are separate
    processes: they share a lock file. Exception to the public-API rule: the
    lock is held by hand, as the other process would.
    """
    import fcntl
    import threading

    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)
    doc.adapter.post_build(doc.build_dir)
    finished = threading.Event()

    def second() -> None:
        doc.adapter.post_build(doc.build_dir)
        finished.set()

    with (tmp_path / "target" / "doc0" / "lock").open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        thread = threading.Thread(target=second)
        thread.start()
        assert not finished.wait(0.5)
        fcntl.flock(other, fcntl.LOCK_UN)
    thread.join(timeout=20)

    assert finished.is_set()


def test_post_build_works_when_doc0_is_not_installed(tmp_path, fake_cargo, monkeypatch):
    """
    A source checkout has no installed metadata. Exception to the public-API
    rule: the lookup of the doc0 version is patched to fail.
    """
    from importlib.metadata import PackageNotFoundError

    def missing(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr("doc0.embed.module_version", missing)
    make_crate(tmp_path)
    doc = Doc0.load(tmp_path)

    assert doc.adapter.post_build(doc.build_dir) == 0
    assert (tmp_path / "target" / "doc0" / "stamp").read_text().startswith("unknown\n")


def test_serve_rebuilds_the_rustdoc_after_each_sphinx_rebuild(tmp_path, fake_sphinx, fake_cargo):
    make_workspace(tmp_path)
    doc = Doc0.load(tmp_path)

    doc.serve()

    (argv,) = fake_sphinx["serve"].calls
    watched = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--watch"]
    assert watched[:2] == [str(tmp_path / "alpha"), str(tmp_path / "macros")]
    assert str(tmp_path / "Cargo.toml") in watched
    post_build = shlex.split(argv[argv.index("--post-build") + 1])
    assert post_build[1:] == ["-P", "-m", "doc0", "post-build", "--root", str(tmp_path)]
    # The output dir (where the pages are copied) is ignored by sphinx-autobuild,
    # and so is target/.
    assert argv[1] == str(doc.build_dir)
    assert re.search(argv[argv.index("--re-ignore") + 1], str(tmp_path / "alpha" / "target" / "doc0" / "x"))


def test_the_post_build_command_runs_cargo_doc_and_copies_the_pages(tmp_path, fake_cargo):
    from typer.testing import CliRunner

    from doc0.cli import app

    make_crate(tmp_path)

    result = CliRunner().invoke(app, ["post-build", "--root", str(tmp_path)])

    assert result.exit_code == 0
    assert (tmp_path / "dist" / "docs" / "api" / "rust" / "alpha_lib" / "index.html").is_file()


def test_the_post_build_command_exits_with_the_status_of_cargo(tmp_path, fake_cargo, monkeypatch):
    from typer.testing import CliRunner

    from doc0.cli import app

    make_crate(tmp_path)
    monkeypatch.setenv("FAKE_STATUS", "101")

    assert CliRunner().invoke(app, ["post-build", "--root", str(tmp_path)]).exit_code == 101


def test_the_post_build_command_is_not_listed_in_the_help():
    from typer.testing import CliRunner

    from doc0.cli import app

    assert "post-build" not in CliRunner().invoke(app, ["--help"]).output


@needs_cargo
def test_post_build_without_documented_crates_does_nothing(tmp_path, fake_cargo):
    make_crate(tmp_path, lib=False)
    doc = Doc0.load(tmp_path)

    assert doc.adapter.post_build(doc.build_dir) == 0
    assert not fake_cargo.exists()


def test_build_runs_the_post_build_step_after_sphinx(tmp_path, fake_sphinx, fake_cargo):
    make_crate(tmp_path)

    assert Doc0.load(tmp_path).build() == 0

    assert len(fake_sphinx["build"].calls) == 1
    assert fake_cargo.read_text().startswith("doc --no-deps")


def test_build_exits_with_the_status_of_cargo(tmp_path, fake_sphinx, fake_cargo, monkeypatch):
    make_crate(tmp_path)
    monkeypatch.setenv("FAKE_STATUS", "101")

    assert Doc0.load(tmp_path).build() == 101


def test_build_does_not_run_cargo_doc_when_sphinx_fails(tmp_path, fake_sphinx, fake_cargo):
    make_crate(tmp_path)
    fake_sphinx["build"].returncode = 2

    assert Doc0.load(tmp_path).build() == 2
    assert not fake_cargo.exists()


# ---------------------------------------------------------------------------
# The Sphinx site: navigation of the doc0 theme
# ---------------------------------------------------------------------------


@needs_cargo
def test_theme_navigation_links_the_rustdoc_pages_and_leaves_the_rust_page_out_of_the_guides(
    tmp_path,
):
    make_workspace(tmp_path, metadata='[workspace.metadata.doc-zero]\nname = "Greek"')
    write(tmp_path / "docs" / "user-guide.rst", "User guide\n==========\n\nHow to use it.\n")
    Doc0.load(tmp_path, theme="doc0").init()
    out = tmp_path / "html"

    # In a process of its own, as Read the Docs runs it.
    run([sys.executable, "-m", "sphinx", "-q", "-W", "--keep-going", tmp_path / "docs", out])

    def sidebar(page: str) -> str:
        return (out / page).read_text().split("<main")[0]

    # The links are relative to each page.
    for page, href in [
        ("index.html", "api/rust/alpha_lib/index.html"),
        ("user-guide.html", "api/rust/alpha_lib/index.html"),
        ("api/rust.html", "rust/alpha_lib/index.html"),
    ]:
        nav = sidebar(page).split('id="nav-modules"')[1]
        assert nav.startswith(">Crates</h2>")
        assert f'<a href="{href}">alpha_lib</a>' in nav
        assert "beta" not in nav
    # The table of the Rust page: name, kind, version, description.
    table = (out / "api" / "rust.html").read_text()
    assert 'class="doc0-summary' in table and "<code" in table and "1.2.3" in table
    assert "Rust API" not in sidebar("index.html").split('id="nav-guides"')[1].split("</section>")[0]
    assert '<a href="rust/alpha_lib/index.html">' in (out / "api" / "rust.html").read_text()
    assert "<title>Rust API" in (out / "api" / "rust.html").read_text()
