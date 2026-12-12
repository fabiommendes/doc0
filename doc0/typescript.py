"""
The ``LanguageAdapter`` for TypeScript libraries (``package.json``).

Internal module: not re-exported from ``doc0``.

Everything doc0 shows comes from ``package.json``, read without running
node. The API reference is the output of TypeDoc, the project's own copy
(``node_modules/.bin/typedoc``), built after Sphinx and written to
``api/ts/`` of the HTML output: Sphinx only gets a page, ``api/ts.rst``,
that links to it. TypeDoc finds the entry points itself, from the
``exports`` of the package.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path
from typing import Any

from .embed import copy_fonts, escape_rst, locked, palette_css, write_if_changed
from .errors import Doc0Error
from .project import (
    ApiDocs,
    Author,
    NavLink,
    ProjectConfig,
    ProjectMetadata,
    ReadTheDocs,
    Watch,
)
from .tree import GENERATED_NOTICE, DocFile

__all__ = ["TypeScriptAdapter"]

log = getLogger(__name__)

#: The files of the TypeDoc look, see ``doc0/_typedoc``.
TYPEDOC_DIR = Path(__file__).parent / "_typedoc"

#: Where the TypeDoc pages go, relative to the HTML output.
TS_API_DIR = "api/ts"

#: Where the look files and the lock are, relative to the project root.
CACHE_DIR = Path("node_modules") / ".cache" / "doc0"

#: ``"Name <email> (url)"``, where the email and the url may be missing.
PERSON_RE = re.compile(
    r"^\s*(?P<name>[^<(]*?)\s*(?:<(?P<email>[^>]*)>)?\s*(?:\((?P<url>[^)]*)\))?\s*$"
)

#: The ``user/repo`` shorthand of ``repository``.
GITHUB_SHORTHAND_RE = re.compile(r"^[\w.-]+/[\w.-]+$")


@dataclass
class TypeScriptAdapter:
    """
    A TypeScript library: a ``package.json`` with a ``tsconfig.json`` or a
    ``types`` field. Monorepos (``workspaces``) are not supported.
    """

    root: Path

    #: Whether TypeDoc warnings are errors (``Doc0.load(strict=...)``).
    strict: bool = False

    @staticmethod
    def accepts(root: Path) -> bool:
        """
        Whether ``root`` has a ``package.json`` and a ``tsconfig.json``, or
        a ``types`` (or ``typings``) field.
        """
        if not (root / "package.json").is_file():
            return False
        manifest = _load_manifest(root / "package.json")
        if manifest is None:
            return False
        return (root / "tsconfig.json").is_file() or any(
            isinstance(manifest.get(key), str) for key in ("types", "typings")
        )

    def config(self) -> ProjectConfig:
        """
        The ``"doc-zero"`` object of ``package.json``.
        """
        values = _read_manifest(self.root / "package.json").get("doc-zero")
        if values is not None and not isinstance(values, dict):
            log.warning('Ignoring "doc-zero" in package.json: expected an object')
        return ProjectConfig(
            values if isinstance(values, dict) else {}, table='"doc-zero"', file="package.json"
        )

    def metadata(self) -> ProjectMetadata:
        """
        Name, version, authors and links from ``package.json``.

        Raises ``Doc0Error`` for a package with ``workspaces``.
        """
        manifest = self._manifest()
        people = [manifest.get("author"), *_as_list(manifest.get("contributors"))]
        authors = tuple(author for person in people if (author := _parse_person(person)))

        links: dict[str, str] = {}
        urls = (
            ("Homepage", manifest.get("homepage")),
            ("Repository", _url_of(manifest.get("repository"), normalize=_repository_url)),
            ("Issues", _url_of(manifest.get("bugs"))),
        )
        for label, url in urls:
            if isinstance(url, str) and url.startswith(("http://", "https://")) and url not in links:
                links[url] = label
        return ProjectMetadata(
            root=self.root,
            name=_string(manifest.get("name")),
            version=_string(manifest.get("version")),
            authors=authors,
            links=tuple((label, url) for url, label in links.items()),
        )

    def api(self, doc_root: Path, *, theme: str, strict: bool) -> ApiDocs:
        """
        The page ``api/ts.rst``, with a link to the TypeDoc output. TypeDoc
        itself runs in ``post_build``.

        Raises ``Doc0Error`` for a package with ``workspaces``.
        """
        manifest = self._manifest()
        name = _string(manifest.get("name")) or self.root.resolve().name
        commands, reproducible = self._install_commands()
        has_rtd_config = any(
            (self.root / file).is_file() for file in (".readthedocs.yml", ".readthedocs.yaml")
        )
        if not reproducible and not has_rtd_config:
            log.warning(
                "No lockfile (package-lock.json, pnpm-lock.yaml or yarn.lock): the "
                "Read the Docs build installs the latest matching dependencies and is "
                "not reproducible"
            )
        page = render_ts_page(
            name,
            version=_string(manifest.get("version")),
            description=_string(manifest.get("description")),
            subpaths=_export_names(name, manifest.get("exports")),
            summary=theme == "doc0",
        )
        return ApiDocs(
            files={doc_root / "api" / "ts.rst": DocFile(f".. {GENERATED_NOTICE}\n\n{page}\n")},
            owned_dirs={doc_root / "api": ()},
            external=[NavLink(name, f"{TS_API_DIR}/index.html")],
            entry="api/ts",
            nav_title="Package",
            rtd=ReadTheDocs(
                tools={"nodejs": "latest"}, install_project=False, commands=commands
            ),
        )

    def watch(self) -> Watch:
        """
        ``package.json``, ``tsconfig.json`` and the sources (``src/``, or the
        project root without it), but not ``node_modules``, ``.git`` or
        ``dist``. ``doc0 serve`` runs TypeDoc after each Sphinx rebuild
        (``post_build``).
        """
        paths = [self.root / "package.json"]
        if (self.root / "tsconfig.json").is_file():
            paths.append(self.root / "tsconfig.json")
        paths.append(self.root / "src" if (self.root / "src").is_dir() else self.root)
        return Watch(paths=paths, ignore=r"/(node_modules|\.git|dist)/", post_build=True)

    def test(self, *, strict: bool) -> int:
        """
        TypeScript projects have no doctests: warns and returns 0.
        """
        self._manifest()
        log.warning("TypeScript projects have no doctests: nothing to test")
        return 0

    def post_build(self, build_dir: Path) -> int:
        """
        Run the TypeDoc of the project (``node_modules/.bin/typedoc``) with
        the doc0 look, writing ``api/ts/`` of ``build_dir``, then add the
        fonts of the look. Returns the status of TypeDoc. With ``strict``,
        TypeDoc warnings are errors.

        An ``typedoc.json`` of the project still applies to the options that
        doc0 does not pass.

        Raises ``Doc0Error`` if TypeDoc or node is missing.
        """
        self._manifest()
        typedoc = self.root / "node_modules" / ".bin" / ("typedoc.cmd" if os.name == "nt" else "typedoc")
        if not typedoc.is_file():
            install = self._install_commands()[0][-1]
            raise Doc0Error(
                "typedoc not found in node_modules: add it to the devDependencies of "
                f"package.json and run `{install}`"
            )
        if shutil.which("node") is None:
            raise Doc0Error("node not found: install it (https://nodejs.org)")

        cache = self.root / CACHE_DIR
        cache.mkdir(parents=True, exist_ok=True)
        stylesheet = write_if_changed(cache / "typedoc.css", typedoc_css())
        script = write_if_changed(
            cache / "back-link.js", (TYPEDOC_DIR / "back-link.js").read_text(encoding="utf-8")
        )
        # TypeDoc names the module of the "." export with an empty string;
        # the plugin uses the package name. --plugin would replace the
        # project's plugins, so the plugin is added by a preload instead.
        write_if_changed(
            cache / "rename-root.mjs", (TYPEDOC_DIR / "rename-root.mjs").read_text(encoding="utf-8")
        )
        preload = write_if_changed(
            cache / "preload.mjs", (TYPEDOC_DIR / "preload.mjs").read_text(encoding="utf-8")
        )
        node_options = " ".join(
            filter(None, [os.environ.get("NODE_OPTIONS"), f"--import={preload.as_uri()}"])
        )
        destination = build_dir / TS_API_DIR
        command = [
            str(typedoc),
            "--out", str(destination),
            "--cleanOutputDir",
            "--sort", "source-order",
            "--customCss", str(stylesheet),
            "--customJs", str(script),
        ]  # fmt: skip
        if self.strict:
            command.append("--treatWarningsAsErrors")
        # Held until the fonts are copied: a ``doc0 build`` and the
        # post-build command of ``doc0 serve`` must not mix their pages.
        with locked(cache / "lock"):
            status = subprocess.run(
                command, cwd=self.root, env={**os.environ, "NODE_OPTIONS": node_options}
            ).returncode
            if status:
                return status
            copy_fonts(destination / "assets")
        return 0

    def _manifest(self) -> dict[str, Any]:
        """
        The parsed ``package.json``.

        Raises ``Doc0Error`` for a package with ``workspaces``.
        """
        manifest = _read_manifest(self.root / "package.json")
        if manifest.get("workspaces"):
            raise Doc0Error(
                "package.json has workspaces: monorepos are not supported yet"
            )
        return manifest

    def _install_commands(self) -> tuple[list[str], bool]:
        """
        The commands that install the dependencies the way the lockfile of
        the project root says, and whether there is a lockfile (without one,
        the install is not reproducible).
        """
        if (self.root / "package-lock.json").is_file():
            return ["npm ci"], True
        if (self.root / "pnpm-lock.yaml").is_file():
            return ["npm install -g pnpm", "pnpm install --frozen-lockfile"], True
        if (self.root / "yarn.lock").is_file():
            if (self.root / ".yarnrc.yml").is_file():  # Yarn 2+
                return [
                    "npm install -g corepack",
                    "corepack enable",
                    "yarn install --immutable",
                ], True
            return [
                "npm install -g corepack",
                "corepack enable",
                "yarn install --frozen-lockfile",
            ], True
        return ["npm install"], False


def render_ts_page(
    name: str,
    *,
    version: str | None,
    description: str | None,
    subpaths: list[str],
    summary: bool = False,
) -> str:
    """
    The reST of ``api/ts.rst``: a table with a link to the TypeDoc output,
    the kind (``package``), version and description of the package, then the
    list of its ``exports`` subpaths, as text. With ``summary`` (the doc0
    theme), the table has the class that styles the Python summary tables.
    """
    lines = ["TypeScript API", "==============", "", ".. list-table::"]
    if summary:
        lines.append("   :class: doc0-summary")
    lines += [
        "   :widths: auto",
        "",
        f"   * - `{name} <ts/index.html>`__",
        "     - ``package``",
        f"     - {escape_rst(version or '')}".rstrip(),
        f"     - {escape_rst(description or '')}".rstrip(),
    ]
    if subpaths:
        lines += ["", "Entry points:", ""]
        lines += [f"- ``{subpath}``" for subpath in subpaths]
    return "\n".join(lines)


def typedoc_css() -> str:
    """
    The stylesheet of the TypeDoc pages: the palette of the doc0 theme
    (the part of ``doc0.css`` between its palette markers), then the TypeDoc
    variables set from it.

    TypeDoc sets ``data-theme="os"`` when the user follows the system, where
    the palette only expects no ``data-theme``: the palette selector is
    widened to match both.

    Raises ``ValueError`` if the markers are missing.
    """
    css = palette_css((TYPEDOC_DIR / "typedoc.css").read_text(encoding="utf-8"))
    return css.replace(
        ":root:not([data-theme])", ':root:not([data-theme="light"]):not([data-theme="dark"])'
    )


def _read_manifest(path: Path) -> dict[str, Any]:
    """
    The parsed ``package.json``, or an empty object if it is missing, invalid
    or not an object.
    """
    return _load_manifest(path) or {}


def _load_manifest(path: Path) -> dict[str, Any] | None:
    """
    The parsed ``package.json``, or ``None`` (and a warning, unless the file
    is missing) if it is missing, invalid or not an object.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        log.warning("Cannot read %s: %s", path.name, exc)
        return None
    if not isinstance(data, dict):
        log.warning("Ignoring %s: expected an object", path.name)
        return None
    return data


def _string(value: object) -> str | None:
    """
    ``value`` if it is a string, else ``None``.
    """
    return value if isinstance(value, str) else None


def _as_list(value: object) -> list[object]:
    """
    ``value`` if it is a list, else an empty list.
    """
    return value if isinstance(value, list) else []


def _parse_person(person: object) -> Author | None:
    """
    An ``author`` or ``contributors`` item: ``"Name <email> (url)"`` or
    ``{name, email}``. ``None`` if it has neither name nor email.
    """
    if isinstance(person, str):
        match = PERSON_RE.match(person)
        name, email = (match["name"], match["email"]) if match else (person.strip(), None)
    elif isinstance(person, dict):
        name, email = _string(person.get("name")), _string(person.get("email"))
    else:
        return None
    if not (name or email):
        return None
    return Author(name or None, email or None)


def _url_of(value: object, normalize: Callable[[str], str | None] | None = None) -> str | None:
    """
    A URL given as a string or as an object with a ``url`` field, passed
    through ``normalize`` if given.
    """
    url = _string(value.get("url") if isinstance(value, dict) else value)
    if url and normalize is not None:
        return normalize(url)
    return url


def _repository_url(url: str) -> str | None:
    """
    The https URL of a ``repository``: ``git+`` and ``.git`` (and a
    ``#fragment`` after it) are dropped, the ``github:``, ``gitlab:`` and
    ``bitbucket:`` prefixes and the ``user/repo`` shorthand (GitHub) are
    expanded, and the ssh and scp forms become https. ``None`` if the result
    is not an http(s) URL.
    """
    url = url.strip().split("#", 1)[0].removesuffix(".git").removeprefix("git+")
    hosts = {"github": "github.com", "gitlab": "gitlab.com", "bitbucket": "bitbucket.org"}
    prefix, _, rest = url.partition(":")
    if prefix in hosts and not rest.startswith("//"):
        return f"https://{hosts[prefix]}/{rest}"
    if GITHUB_SHORTHAND_RE.match(url):
        return f"https://github.com/{url}"
    if url.startswith(("http://", "https://")):
        return url
    # ssh://git@host/path and git://host/path: the same address over https.
    stripped = re.sub(r"^(?:ssh|git)://(?:[^@/]+@)?", "", url)
    if stripped != url:  # ssh://git@github.com:me/repo is the scp form with a scheme
        return "https://" + re.sub(r"^([^:/]+):(?!\d+(?:/|$))", r"\1/", stripped)
    # The scp form, git@host:path.
    if match := re.match(r"^[^@/:]+@([^:/@]+):(?!\d+/)(.+)$", url):
        return f"https://{match[1]}/{match[2]}"
    return None


def _export_names(name: str, exports: object) -> list[str]:
    """
    The subpaths of the ``exports`` of a package, as importers write them:
    ``"."`` is ``name`` and ``"./server"`` is ``name/server``.
    """
    if not isinstance(exports, dict):
        return []
    return [name + key[1:] for key in exports if key.startswith(".")]
