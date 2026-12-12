"""
The ``LanguageAdapter`` for Rust projects (``Cargo.toml``).

Internal module: not re-exported from ``doc0``.

The metadata comes from ``cargo metadata``, which resolves what a manifest
inherits from its workspace. The API reference is the output of ``cargo doc``
(rustdoc), built after Sphinx and copied to ``api/rust/`` of the HTML output:
Sphinx only gets a page, ``api/rust.rst``, that links to each crate.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as module_version
from logging import getLogger
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

from .errors import Doc0Error
from .project import ApiDocs, Author, NavLink, ProjectConfig, ProjectMetadata, Watch
from .tree import GENERATED_NOTICE, DocFile

__all__ = ["CargoAdapter", "Crate"]

log = getLogger(__name__)

#: The files of the rustdoc look, see ``doc0/_rustdoc``.
RUSTDOC_DIR = Path(__file__).parent / "_rustdoc"

#: The fonts of the doc0 theme, which the rustdoc stylesheet loads from
#: ``doc0-fonts/`` next to it.
FONTS_DIR = Path(__file__).parent / "_sphinx_theme" / "static" / "fonts"

#: Where the fonts go, relative to ``api/rust/``: the ``url()`` of the stylesheet.
FONTS_DESTINATION = "doc0-fonts"

#: The doc0 theme stylesheet, whose palette rustdoc pages reuse.
THEME_CSS = Path(__file__).parent / "_sphinx_theme" / "static" / "doc0.css"

#: Where the rustdoc pages go, relative to the HTML output.
RUST_API_DIR = "api/rust"

#: The file of ``target/doc0`` that records what the pages there were made from.
STAMP_FILE = "stamp"

#: The file of ``target/doc0`` locked while the pages are made and copied.
LOCK_FILE = "lock"

#: Cargo target kinds that rustdoc documents as a library.
LIBRARY_KINDS = {"lib", "rlib", "proc-macro"}

#: Comments around the color palette in ``doc0.css``.
PALETTE_START = "/* doc0-palette:start */"
PALETTE_END = "/* doc0-palette:end */"

AUTHOR_RE = re.compile(r"^\s*(?P<name>[^<]*?)\s*(?:<(?P<email>[^>]*)>)?\s*$")


@dataclass(frozen=True)
class Crate:
    """
    A workspace member with a library, documented by rustdoc.
    """

    #: The cargo package name, as ``cargo doc -p`` takes it.
    package: str

    #: The library name: the rustdoc directory is ``api/rust/<name>/``.
    name: str

    description: str | None

    version: str

    #: The directory of the crate, where its ``Cargo.toml`` is.
    path: Path


@dataclass
class CargoAdapter:
    """
    A Rust project: a crate or a workspace. The root ``Cargo.toml`` has a
    ``[package]`` or a ``[workspace]`` table.
    """

    root: Path

    _cargo: dict[str, Any] | None = field(default=None, init=False, repr=False)

    @staticmethod
    def accepts(root: Path) -> bool:
        """
        Whether ``root`` has a ``Cargo.toml`` with a ``[package]`` or
        ``[workspace]`` table.
        """
        manifest = _read_manifest(root / "Cargo.toml")
        return "package" in manifest or "workspace" in manifest

    def config(self) -> ProjectConfig:
        """
        ``[package.metadata.doc-zero]``, or ``[workspace.metadata.doc-zero]``
        in a virtual workspace (one without a ``[package]``).
        """
        manifest = _read_manifest(self.root / "Cargo.toml")
        section = "package" if "package" in manifest else "workspace"
        table = f"[{section}.metadata.doc-zero]"
        values: object = manifest.get(section)
        for key in ("metadata", "doc-zero"):
            values = values.get(key) if isinstance(values, dict) else None
        if values is not None and not isinstance(values, dict):
            log.warning("Ignoring %s in Cargo.toml: expected a table", table)
        return ProjectConfig(
            values if isinstance(values, dict) else {}, table=table, file="Cargo.toml"
        )

    def metadata(self) -> ProjectMetadata:
        """
        Metadata of the root package, from ``cargo metadata``. A virtual
        workspace has no package: its name is ``name`` in the doc0 table, else
        the name of the directory, and it has no version.

        Raises ``Doc0Error`` if cargo is missing or fails.
        """
        package = self._root_package()
        if package is None:
            name = self.config().values.get("name")
            return ProjectMetadata(
                root=self.root, name=name if isinstance(name, str) else self.root.resolve().name
            )

        readme = package.get("readme")
        urls = (package.get("homepage"), package.get("repository"), package.get("documentation"))
        labels = ("Homepage", "Repository", "Documentation")
        links: dict[str, str] = {}
        for label, url in zip(labels, urls):
            if isinstance(url, str) and url and url not in links:
                links[url] = label
        return ProjectMetadata(
            root=self.root,
            name=package["name"],
            version=package["version"],
            authors=tuple(_parse_author(text) for text in package["authors"]),
            readme=(
                Path(package["manifest_path"]).parent / readme
                if isinstance(readme, str) and readme.lower().endswith(".md")
                else None
            ),
            links=tuple((label, url) for url, label in links.items()),
        )

    def crates(self) -> list[Crate]:
        """
        The documented crates, in the order of the workspace members: those
        with a documented library target (``doc = false`` excludes it),
        except ``publish = false`` ones.

        If the project root is a member of a workspace whose root is above
        it, only the root package is considered.

        Raises ``Doc0Error`` if cargo is missing or fails.
        """
        data = self._metadata()
        packages = {package["id"]: package for package in data["packages"]}
        crates = []
        members = data["workspace_members"]
        if not self._is_workspace_root():
            root_package = self._root_package()
            members = [name for name in members if packages[name] is root_package]
        for member in members:
            package = packages[member]
            library = next(
                (
                    t
                    for t in package["targets"]
                    if LIBRARY_KINDS & set(t["kind"]) and t.get("doc", True)
                ),
                None,
            )
            # ``cargo metadata`` shows ``publish = false`` as an empty list.
            if library is None or package["publish"] == []:
                continue
            crates.append(
                Crate(
                    package=package["name"],
                    name=library["name"].replace("-", "_"),
                    description=package["description"],
                    version=package["version"],
                    path=Path(package["manifest_path"]).parent,
                )
            )
        return crates

    def api(self, doc_root: Path, *, theme: str, strict: bool) -> ApiDocs:
        """
        The page ``api/rust.rst``, with a link to the rustdoc of each crate.
        The rustdoc itself is built by ``post_build``.
        """
        crates = self.crates()
        if not crates:
            log.warning("No crate with a library to document: the site has only the guides")
        files = (
            {
                doc_root / "api" / "rust.rst": DocFile(
                    f".. {GENERATED_NOTICE}\n\n{render_rust_page(crates, summary=theme == "doc0")}\n"
                )
            }
            if crates
            else {}
        )
        return ApiDocs(
            files=files,
            owned_dirs={doc_root / "api": ()},
            external=[
                NavLink(crate.name, f"{RUST_API_DIR}/{crate.name}/index.html") for crate in crates
            ],
            entry="api/rust" if crates else None,
            rtd_tools={"rust": "latest"},
            rtd_install_project=False,
        )

    def watch(self) -> Watch:
        """
        The directories of the documented crates (their sources and
        ``Cargo.toml``), but not ``target/``, plus the ``Cargo.toml`` of the
        project root and of every other workspace member (not their sources). ``doc0 serve`` rebuilds the
        rustdoc pages after each Sphinx build (``post_build``).
        """
        paths = [crate.path for crate in self.crates()]
        manifests = [self.root / "Cargo.toml"]
        if self._is_workspace_root():
            manifests += [Path(package["manifest_path"]) for package in self._metadata()["packages"]]
        paths += [manifest for manifest in dict.fromkeys(manifests) if manifest.parent not in paths]
        return Watch(paths=paths, ignore=r"/target/", post_build=True)

    def post_build(self, build_dir: Path) -> int:
        """
        Run ``cargo doc`` for the documented crates, with the doc0 look, and
        copy the pages (and the fonts of the look) to ``api/rust/`` of
        ``build_dir``. Returns the status of cargo.

        The pages of an earlier run are deleted only when the stamp (see
        ``_stamp``) changed. Otherwise cargo skips the crates that did not
        change, which makes ``doc0 serve`` fast.

        The look goes through ``--config build.rustdocflags``, which cargo
        joins with the flags of the project, unlike ``RUSTDOCFLAGS``.
        """
        crates = self.crates()
        if not crates:
            return 0
        target = self.root / "target" / "doc0"
        assets = target / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        # Same flags on every build, so cargo does not see them change.
        stylesheet = _write_if_changed(assets / "doc0.css", rustdoc_css())
        back_bar = _write_if_changed(
            assets / "back-bar.html", (RUSTDOC_DIR / "back-bar.html").read_text(encoding="utf-8")
        )
        flags = ["--extend-css", str(stylesheet), "--html-before-content", str(back_bar)]
        command = [
            "cargo", "doc", "--no-deps",
            "--target-dir", str(target),
            "--config", f"build.rustdocflags={json.dumps(flags)}",
        ]  # fmt: skip
        for crate in crates:
            command += ["-p", crate.package]
        # Held until the pages are copied: a ``doc0 build`` and the
        # post-build command of ``doc0 serve`` must not mix their pages.
        with _locked(target / LOCK_FILE):
            # rustdoc merges what it writes with what is in doc/ (the crate list,
            # the search index), so a crate documented by an earlier run (now
            # private, say) or pages made with another look must be deleted.
            stamp_file = target / STAMP_FILE
            stamp = _stamp(crates, stylesheet, back_bar)
            if not (target / "doc").is_dir() or _read_text(stamp_file) != stamp:
                shutil.rmtree(target / "doc", ignore_errors=True)
                stamp_file.unlink(missing_ok=True)
            status = self._run(command)
            if status:
                return status
            stamp_file.write_text(stamp, encoding="utf-8")
            if not (target / "doc").is_dir():
                raise Doc0Error("cargo doc produced no documentation for the crates of the project")

            destination = build_dir / RUST_API_DIR
            shutil.rmtree(destination, ignore_errors=True)
            shutil.copytree(target / "doc", destination)
            shutil.copytree(FONTS_DIR, destination / FONTS_DESTINATION)
        return 0

    def test(self, *, strict: bool) -> int:
        """
        ``cargo test --doc --workspace``, or ``-p <package>`` instead when the
        project root is a member of a workspace above it. Returns 0 if it
        passed, else 1.
        """
        scope = ["--workspace"]
        if not self._is_workspace_root():
            root_package = self._root_package()
            assert root_package is not None  # a workspace root has a [workspace] table
            scope = ["-p", root_package["name"]]
        return 1 if self._run(["cargo", "test", "--doc", *scope]) else 0

    def _run(self, command: list[str]) -> int:
        """
        Run cargo in the project root, with the environment of the user and
        the output going to the terminal. Returns its exit status. Callers
        have run ``cargo metadata`` first, which reports a missing cargo.
        """
        return subprocess.run(command, cwd=self.root).returncode

    def _metadata(self) -> dict[str, Any]:
        """
        The output of ``cargo metadata``, run once.
        """
        if self._cargo is None:
            command = ["cargo", "metadata", "--format-version", "1", "--no-deps"]
            try:
                result = subprocess.run(
                    command + ["--manifest-path", str(self.root / "Cargo.toml")],
                    cwd=self.root,
                    capture_output=True,
                    text=True,
                )
            except FileNotFoundError as exc:
                raise Doc0Error(
                    "cargo not found: install the Rust toolchain (https://rustup.rs)"
                ) from exc
            if result.returncode:
                raise Doc0Error(f"cargo metadata failed:\n{result.stderr.strip()}")
            self._cargo = json.loads(result.stdout)
        return self._cargo

    def _is_workspace_root(self) -> bool:
        """
        Whether the project root is the root of its workspace (a package
        with no workspace above it is its own workspace root).
        """
        return Path(self._metadata()["workspace_root"]).resolve() == self.root.resolve()

    def _root_package(self) -> dict[str, Any] | None:
        """
        The package whose manifest is the root ``Cargo.toml``, if any.
        """
        manifest = (self.root / "Cargo.toml").resolve()
        for package in self._metadata()["packages"]:
            if Path(package["manifest_path"]).resolve() == manifest:
                return package  # type: ignore[no-any-return]
        return None


def render_rust_page(crates: list[Crate], *, summary: bool = False) -> str:
    """
    The reST of ``api/rust.rst``: a table with a link to the rustdoc of each
    crate, its kind, version and description. With ``summary`` (the doc0
    theme), the table has the class that styles the Python summary tables.
    """
    lines = ["Rust API", "========", "", ".. list-table::"]
    if summary:
        lines.append("   :class: doc0-summary")
    lines += ["   :widths: auto", ""]
    for crate in crates:
        lines += [
            f"   * - `{crate.name} <rust/{crate.name}/index.html>`__",
            "     - ``crate``",
            f"     - {_escape_rst(crate.version)}",
            f"     - {_escape_rst(crate.description or '')}".rstrip(),
        ]
    return "\n".join(lines)


def rustdoc_css() -> str:
    """
    The stylesheet of the rustdoc pages: the palette of the doc0 theme
    (the part of ``doc0.css`` between its palette markers), then the rustdoc
    variables set from it.

    Raises ``ValueError`` if the markers are missing.
    """
    theme = THEME_CSS.read_text(encoding="utf-8")
    _, start, rest = theme.partition(PALETTE_START)
    palette, end, _ = rest.partition(PALETTE_END)
    if not (start and end):
        raise ValueError(f"{PALETTE_START} ... {PALETTE_END} not found in {THEME_CSS}")
    return palette + (RUSTDOC_DIR / "rustdoc.css").read_text(encoding="utf-8")


def _stamp(crates: list[Crate], stylesheet: Path, back_bar: Path) -> str:
    """
    What the pages in ``target/doc0/doc`` depend on, besides what cargo
    tracks: the documented crates, the content of the files of the look
    (cargo only sees their path) and the doc0 version. When it changes, the
    pages must be made again from scratch.
    """
    digest = hashlib.sha256()
    for part in (stylesheet.read_bytes(), back_bar.read_bytes()):
        digest.update(part)
    crate_names = ",".join(sorted(crate.package for crate in crates))
    try:
        doc0_version = module_version("doc-zero")
    except PackageNotFoundError:  # run from a source checkout, not installed
        doc0_version = "unknown"
    return f"{doc0_version}\n{crate_names}\n{digest.hexdigest()}\n"


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """
    Hold an exclusive lock on the file ``path`` (created if missing), which
    other processes wait for. Without ``fcntl`` (Windows), there is no lock.
    """
    if fcntl is None:  # pragma: no cover - Windows
        yield
        return
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read_text(path: Path) -> str | None:
    """
    The content of ``path``, or ``None`` if it does not exist.
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _write_if_changed(path: Path, content: str) -> Path:
    """
    Write ``content`` to ``path`` unless it already has it (keeps the
    modification time, which cargo watches). Returns ``path``.
    """
    if not path.is_file() or path.read_text(encoding="utf-8") != content:
        path.write_text(content, encoding="utf-8")
    return path


def _escape_rst(text: str) -> str:
    """
    Escape the characters of ``text`` that reST would read as markup, and
    join its lines.
    """
    return re.sub(r"([\\*`|_\[\]<>])", r"\\\1", " ".join(text.split()))


def _parse_author(text: str) -> Author:
    """
    ``"Name <email>"``, where either part may be missing.
    """
    match = AUTHOR_RE.match(text)
    if match is None:  # a stray "<" or ">": keep the text as the name
        return Author(text.strip() or None, None)
    return Author(match["name"] or None, match["email"] or None)


def _read_manifest(path: Path) -> dict[str, Any]:
    """
    The parsed ``Cargo.toml``, or an empty table if it is missing or invalid.
    """
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        log.warning("Cannot read %s: %s", path.name, exc)
        return {}
