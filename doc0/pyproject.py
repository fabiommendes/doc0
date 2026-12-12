from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path
from typing import Any, NotRequired, TypedDict, overload
from warnings import warn

from .errors import ConfigError, LayoutError
from .module import ModuleSpec

log = getLogger(__name__)
type TomlValue = str | int | float | bool | None | list[Any] | dict[str, Any]


@dataclass
class PyProject:
    """
    A Python project with its source and documentation.
    """

    #: Path to the root of the project
    root: Path

    #: Raw data from the pyproject.toml file
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """
        Load the pyproject.toml file if it exists.
        """
        pyproject_path = self.root / "pyproject.toml"
        if pyproject_path.exists():
            with pyproject_path.open("rb") as f:
                try:
                    self.data = tomllib.load(f)
                except tomllib.TOMLDecodeError as exc:
                    raise ConfigError(f"Invalid TOML in {pyproject_path}: {exc}") from exc
        else:
            warn("pyproject.toml not found")

    @property
    def project(self) -> dict[str, TomlValue]:
        project: dict[str, TomlValue] = self.data.get("project", {})
        return project

    @property
    def name(self) -> str:
        return self.get("project.name", type=str)

    @property
    def version(self) -> str:
        return self.get("project.version", type=str)

    @property
    def description(self) -> str:
        return self.get("project.description", type=str)

    @property
    def authors(self) -> list[Author]:
        data = self.get("project.authors", type=list)
        return [Author(**item) for item in data]  # type: ignore[typeddict-item]

    def __getitem__(self, key: str) -> TomlValue:
        data = self.data
        for part in key.split("."):
            try:
                data = data[part]
            except KeyError:
                raise KeyError(key)
        return data

    @overload
    def get[T](self, key: str, /, *, default: T | None = None, type: type[T]) -> T: ...

    @overload
    def get(self, key: str, /, default: TomlValue = None) -> TomlValue: ...

    def get(self, key: str, /, default: Any = None, *, type: Any = None) -> Any:
        """
        Get configuration key and possibly assert it has the given type.

        Args:
            key: The key to get, using dot notation for nested keys.
            default: The default value to return if the key is not found.
            type: The type to assert the value has. If None, no assertion is made.
        """
        try:
            value = self[key]
        except KeyError:
            value = default
        if type is not None and value is not None and not isinstance(value, type):
            msg = f"Expected {key} to be of type {type.__name__}, got {value.__class__.__name__}"
            raise TypeError(msg)
        return value

    def find_root_modules(self) -> list[ModuleSpec]:
        """
        Find all root modules in the project.

        The shared facts of the project (root, normalized project name, build
        backend, and ``[tool.uv.build-backend]`` config) are derived once,
        then each known layout is tried in order until one applies:

        1. ``maturin`` -- applies iff ``[build-system].build-backend`` is
           ``"maturin"``. The module name follows maturin's precedence:
           ``[tool.maturin] module-name``, else ``[lib] name`` of the
           ``Cargo.toml`` (``[tool.maturin] manifest-path`` overrides its
           location), else the normalized project name. A dotted name
           (``pkg._core``) is the package ``pkg`` with the extension
           ``_core`` inside. The package is looked up in
           ``[tool.maturin] python-source``, or else in the project root
           (``src/`` if ``rust/Cargo.toml`` exists and holds the package). Modules of this
           layout are imported from the installed environment, since the
           compiled extension is not in the source tree. Only the mixed
           layout is supported: a missing Python package (pure Rust), or
           ``bindings`` of ``bin``, ``cffi`` or ``uniffi``, is a hard error.
        2. ``uv_build`` -- applies iff ``[build-system].build-backend`` is
           ``"uv_build"``. Root modules come from
           ``[tool.uv.build-backend]``'s ``module-root``/``module-name``
           (defaulting to ``"src"`` and the normalized project name,
           respectively). A module that can't be found on disk is a hard
           error: this layout does not fall through to the others.
        3. ``src`` -- applies iff ``<root>/src`` is a directory containing at
           least one package. Root modules are every package directory and
           every top-level ``*.py`` file directly inside ``src/``.
        4. ``toplevel`` -- applies iff ``<root>/<normalized name>/__init__.py``
           exists.

        Returns:
            The list of root module specifications.

        Raises:
            LayoutError: If no layout applies, or if the ``maturin`` or
                ``uv_build`` layout applies but cannot be resolved (module not
                found on disk, pure-Rust or unsupported maturin project).
                It is also a ``RuntimeError``.
            ConfigError: If ``[tool.uv.build-backend].module-name`` has an
                invalid type. It is also a ``ValueError``.
        """
        facts = self._project_facts()
        layouts = (
            ("maturin", self._resolve_maturin_layout),
            ("uv_build", self._resolve_uv_build_layout),
            ("src", self._resolve_src_layout),
            ("toplevel", self._resolve_toplevel_layout),
        )
        reasons: list[str] = []
        for layout_name, resolve in layouts:
            try:
                return resolve(facts)
            except _LayoutInapplicable as exc:
                reasons.append(f"  - {layout_name}: {exc}")

        tried = "\n".join(reasons)
        msg = f"Could not determine the layout of the project at {facts.root}. Tried:\n{tried}"
        raise LayoutError(msg)

    def _project_facts(self) -> _ProjectFacts:
        """
        Derive the facts shared by every layout, once.
        """
        name = self.name
        module_name = normalize_package_name(name) if name else ""
        build_system = self.get("build-system", type=dict, default={})
        build_backend = build_system.get("build-backend")
        uv_build_config = self.get("tool.uv.build-backend", type=dict, default={})
        return _ProjectFacts(
            root=self.root,
            module_name=module_name,
            build_backend=build_backend,
            uv_build_config=uv_build_config,
            maturin_config=self.get("tool.maturin", type=dict, default={}),
        )

    def _resolve_maturin_layout(self, facts: _ProjectFacts) -> list[ModuleSpec]:
        if facts.build_backend != "maturin":
            raise _LayoutInapplicable(f"build-backend is {facts.build_backend!r}, not 'maturin'")

        log.info("maturin build system detected")
        config = facts.maturin_config
        bindings = config.get("bindings")
        if bindings in _UNSUPPORTED_MATURIN_BINDINGS:
            msg = (
                f"maturin: bindings = {bindings!r} is not supported: "
                "doc0 documents mixed projects with PyO3 bindings"
            )
            raise LayoutError(msg)

        if "module-name" in config:
            module_name = config["module-name"]
            if not isinstance(module_name, str) or not module_name:
                raise ConfigError(f"Invalid option: tool.maturin.module-name={module_name!r}")
        else:
            module_name = self._cargo_lib_name(facts, config) or facts.module_name
            if not module_name:
                msg = (
                    "maturin: cannot tell the module name. Set project.name in "
                    "pyproject.toml, tool.maturin.module-name, or [lib] name in Cargo.toml"
                )
                raise ConfigError(msg)
        *package_parts, extension_name = module_name.split(".")
        package_parts = package_parts or [extension_name]

        python_source = config.get("python-source")
        if python_source is None:
            # maturin's default: the project root, or src/ for a project whose
            # Cargo.toml lives in rust/ and that has src/<project name>/ (or one
            # of tool.maturin.python-packages) as a Python package.
            source_root = facts.root
            project_name = self.get("project.name", type=str) or ""
            extra_packages = self._maturin_python_packages(config)
            src_packages = [project_name.replace("-", "_"), *extra_packages]
            if (facts.root / "rust" / "Cargo.toml").is_file() and any(
                name and _is_runtime_package(facts.root / "src", [name])
                for name in src_packages
            ):
                source_root = facts.root / "src"
        elif isinstance(python_source, str):
            source_root = facts.root / python_source
        else:
            raise ConfigError(f"Invalid option: tool.maturin.python-source={python_source!r}")

        if not _is_runtime_package(source_root, package_parts):
            msg = (
                f"maturin: no Python package {'.'.join(package_parts)!r} (a directory with an "
                f"__init__.py) found in {source_root}. doc0 needs a Python package next to the "
                "extension (mixed layout), for example python/<package>/__init__.py with "
                "python-source = 'python' and module-name = '<package>._core'."
            )
            raise LayoutError(msg)

        extension = ".".join([*package_parts, extension_name])
        root_module = package_parts[0]
        return [
            ModuleSpec(name=root_module, path=source_root / root_module, extension=extension)
        ]

    @staticmethod
    def _maturin_python_packages(config: dict[str, TomlValue]) -> list[str]:
        packages = config.get("python-packages", [])
        if not isinstance(packages, list):
            raise ConfigError(f"Invalid option: tool.maturin.python-packages={packages!r}")
        return [name for name in packages if isinstance(name, str)]

    @staticmethod
    def _cargo_lib_name(facts: _ProjectFacts, config: dict[str, TomlValue]) -> str | None:
        """
        The ``[lib] name`` of the project's ``Cargo.toml``, if there is one.
        """
        manifest_path = config.get("manifest-path")
        if manifest_path is None:
            default = next((p for p in ("Cargo.toml", "rust/Cargo.toml") if (facts.root / p).is_file()), None)
            if default is None:
                return None
            manifest_path = default
        if not isinstance(manifest_path, str):
            raise ConfigError(f"Invalid option: tool.maturin.manifest-path={manifest_path!r}")
        manifest = facts.root / manifest_path
        if not manifest.is_file():
            return None
        try:
            cargo = tomllib.loads(manifest.read_text())
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Invalid TOML in {manifest}: {exc}") from exc
        name = cargo.get("lib", {}).get("name")
        return name if isinstance(name, str) else None

    def _resolve_uv_build_layout(self, facts: _ProjectFacts) -> list[ModuleSpec]:
        if facts.build_backend != "uv_build":
            raise _LayoutInapplicable(f"build-backend is {facts.build_backend!r}, not 'uv_build'")

        log.info("uv build system detected")
        module_root_value = facts.uv_build_config.get("module-root", "src")
        module_root = module_root_value if isinstance(module_root_value, str) else "src"
        root = facts.root / module_root
        name = facts.uv_build_config.get("module-name", facts.module_name)

        if isinstance(name, str) and "," in name:
            names: list[str] = [part.strip() for part in name.split(",")]
        elif isinstance(name, str):
            names = [name]
        elif isinstance(name, list) and all(isinstance(part, str) for part in name):
            names = name
        else:
            msg = f"Invalid option: tool.uv.build-backend.module-name={name!r}"
            raise ConfigError(msg)

        specs = []
        for module_name in names:
            # Dotted names are namespace packages: "foo.bar" -> <root>/foo/bar
            expected = root.joinpath(*module_name.split("."))
            path = _existing_module_path(expected)
            if path is None:
                msg = (
                    f"uv_build: module {module_name!r} not found at {expected} "
                    f"(module-root={module_root!r}, module-name={module_name!r})"
                )
                raise LayoutError(msg)
            specs.append(ModuleSpec(name=module_name, path=path))
        return specs

    def _resolve_src_layout(self, facts: _ProjectFacts) -> list[ModuleSpec]:
        src_dir = facts.root / "src"
        if not src_dir.is_dir() or not any(
            item.is_dir() and (item / "__init__.py").exists() for item in src_dir.iterdir()
        ):
            raise _LayoutInapplicable(f"no package found in {src_dir}")

        specs = []
        for item in sorted(src_dir.iterdir(), key=lambda p: p.name):
            if item.is_dir() and (item / "__init__.py").exists():
                specs.append(ModuleSpec(name=item.name, path=item))
            elif item.suffix == ".py":
                specs.append(ModuleSpec(name=item.stem, path=item))
        return specs

    def _resolve_toplevel_layout(self, facts: _ProjectFacts) -> list[ModuleSpec]:
        if not facts.module_name:
            raise _LayoutInapplicable("project has no name")

        package_dir = facts.root / facts.module_name
        if not (package_dir / "__init__.py").exists():
            raise _LayoutInapplicable(f"no package at {package_dir}")

        log.info("toplevel package layout detected")
        return [ModuleSpec(name=facts.module_name, path=package_dir)]


#
# Auxiliary types
#
class Author(TypedDict):
    # PEP 621 allows an author with only a name or only an email.
    name: NotRequired[str]
    email: NotRequired[str]


class _LayoutInapplicable(Exception):
    """
    Raised internally by a layout resolver to signal that the layout does
    not apply to this project. The message is the human-readable reason.
    """


@dataclass(frozen=True)
class _ProjectFacts:
    """
    Facts shared by every layout resolver, derived once from the project.
    """

    #: Path to the root of the project.
    root: Path

    #: Normalized project name (see ``normalize_package_name``), or ``""``
    #: if the project has no name.
    module_name: str

    #: The ``[build-system].build-backend`` value, if any.
    build_backend: str | None

    #: The (possibly empty) ``[tool.uv.build-backend]`` table.
    uv_build_config: dict[str, TomlValue]

    #: The (possibly empty) ``[tool.maturin]`` table.
    maturin_config: dict[str, TomlValue]



#: maturin ``bindings`` that produce no importable PyO3 extension for doc0.
_UNSUPPORTED_MATURIN_BINDINGS = ("bin", "cffi", "uniffi")


def _is_runtime_package(source_root: Path, parts: list[str]) -> bool:
    """
    True if ``source_root/<parts>`` is a Python package at runtime, as maturin
    sees it: every directory on the way has an ``__init__.py``. (maturin also
    accepts a namespace directory for the first part of a dotted name; doc0
    does not.) A stubs-only directory or a crate directory is not one.
    """
    return all(
        source_root.joinpath(*parts[: index + 1], "__init__.py").is_file()
        for index in range(len(parts))
    )


def _existing_module_path(path: Path) -> Path | None:
    """
    Return the package directory at ``path`` or, failing that, the
    single-file module ``path.py``; ``None`` if neither exists.
    """
    if path.is_dir():
        return path
    py_file = path.with_name(path.name + ".py")
    return py_file if py_file.is_file() else None


def normalize_package_name(name: str) -> str:
    """
    Normalize a package name to a valid Python identifier, following uv's
    documented normalization rule: lowercase, with "-" and "." replaced by
    "_" (e.g. "My-Pkg.Tools" -> "my_pkg_tools").

    Args:
        name: The package name to normalize.

    Returns:
        The normalized package name.
    """
    return name.lower().replace("-", "_").replace(".", "_")
