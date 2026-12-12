"""
The ``doc0`` Sphinx theme.

Internal package: it is registered through the ``sphinx.html_themes`` entry
point, so it works in any Sphinx process (``doc0 build``, ``doc0 serve``,
Read the Docs, a bare ``sphinx-build``) without an extension in ``conf.py``.
The theme directory is this package: ``theme.toml``, ``layout.html`` and
``static/``.

The generated ``conf.py`` hands the theme what only doc0 knows through
``html_context``:

``doc0_modules``
    Dotted names of the public modules, in documentation order. The API
    page of a module is ``api/<name>``.
``doc0_external``
    Optional. ``[label, href]`` pairs of API pages that are not Sphinx
    documents (rustdoc output), listed after the modules. ``href`` is
    relative to the root of the output.
``doc0_api_title``
    Optional. Title of the API group in the navigation (default
    ``"Modules"``; ``"Crates"`` for Rust).
``doc0_links``
    ``[label, url]`` pairs from ``[project.urls]``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from docutils import nodes
from sphinx.application import Sphinx
from sphinx.environment.adapters.toctree import global_toctree_for_doc
from sphinx.highlighting import PygmentsBridge
from sphinx.util.typing import ExtensionMetadata

#: Name of the theme and of its entry point.
THEME_NAME = "doc0"

#: Written at the root of the HTML output; ``static/doc0.js`` reads it.
INDEX_FILENAME = "doc0-index.js"

#: The generated API pages live in ``api/``, see ``doc0.base.Doc0.generate``.
API_DIR = "api"

#: The documents the toctree of the index uses to enter the API: the guides
#: navigation leaves them out (see ``_guides_toctree``).
API_ENTRIES = ("_index", "rust")


def setup(app: Sphinx) -> ExtensionMetadata:
    """
    Register the theme and the hooks that feed its navigation.
    """
    app.add_html_theme(THEME_NAME, str(Path(__file__).parent))
    app.add_config_value(
        "pygments_dark_style", "doc0._sphinx_theme.styles.Doc0Dark", "html", types={str}
    )
    app.connect("html-page-context", _add_navigation)
    app.connect("build-finished", _write_filter_index)
    app.connect("build-finished", _write_dark_pygments)
    return {"parallel_read_safe": True, "parallel_write_safe": True}


def _add_navigation(
    app: Sphinx,
    pagename: str,
    templatename: str,
    context: dict[str, Any],
    doctree: nodes.document | None,
) -> None:
    """
    Add to the template context the navigation data ``layout.html`` renders:
    the module list with its common prefixes split off, whether the page is
    an API page, the toctree of the guides, and the pygments stylesheet of
    the dark palette.
    """
    modules: list[str] = list(context.get("doc0_modules") or [])
    external = [
        {"name": label, "prefix": "", "rest": label, "href": href}
        for label, href in context.get("doc0_external") or []
    ]
    context["doc0_nav_modules"] = [_split_prefix(name, modules) for name in modules] + external
    context["doc0_api_module"] = next(
        (name for name in modules if pagename == f"{API_DIR}/{name}"), None
    )
    context["doc0_guides_toc"] = _guides_toctree(app, pagename, bool(modules or external))


def _split_prefix(name: str, modules: list[str]) -> dict[str, str]:
    """
    Split ``name`` into its enclosing package among ``modules`` (the longest
    one, if any) and the rest: ``pkg.sub.mod`` -> ``pkg.sub`` + ``.mod``.
    """
    parents = [other for other in modules if name.startswith(f"{other}.")]
    prefix = max(parents, key=len, default="")
    return {"name": name, "prefix": prefix, "rest": name[len(prefix) :]}


def _guides_toctree(app: Sphinx, pagename: str, has_api: bool) -> str:
    """
    The HTML of the global toctree, open at the current page, without the
    API branch: the modules have a nav group of their own.
    """
    tree = global_toctree_for_doc(
        app.env,
        pagename,
        app.builder,
        tags=app.tags,
        collapse=True,
        includehidden=True,
        titles_only=True,
    )
    if tree is not None and has_api:
        api_uris = {
            app.builder.get_relative_uri(pagename, f"{API_DIR}/{entry}") for entry in API_ENTRIES
        }
        for item in list(tree.findall(nodes.list_item)):
            link = item.next_node(nodes.reference)
            if link is not None and link.get("refuri", "").partition("#")[0] in api_uris:
                item.parent.remove(item)
    if tree is None or not any(True for _ in tree.findall(nodes.list_item)):
        return ""
    return str(app.builder.render_partial(tree)["fragment"])  # type: ignore[attr-defined]


def _write_filter_index(app: Sphinx, exception: Exception | None) -> None:
    """
    Write ``doc0-index.js``, the index of the sidebar filter: for each
    module, the page it is documented in and its objects (name relative to
    the module, kind and anchor), in document order.

    A plain script assigning a global, like Sphinx's ``searchindex.js``, so
    it loads from ``file://`` where ``fetch`` is blocked. Objects are
    grouped by the page that documents them, not by name prefix: a name
    re-exported by a module is listed under that module.
    """
    if exception is not None or app.builder.format != "html":
        return

    modules: list[str] = list(app.config.html_context.get("doc0_modules") or [])
    pages = {f"{API_DIR}/{name}": name for name in modules}
    index: dict[str, dict[str, Any]] = {
        name: {"uri": app.builder.get_target_uri(docname), "items": []}
        for docname, name in pages.items()
    }
    for fullname, entry in app.env.domains.python_domain.objects.items():
        module = pages.get(entry.docname)
        if module is None or entry.aliased or entry.objtype == "module":
            continue
        name = fullname.removeprefix(f"{module}.")
        index[module]["items"].append([name, entry.objtype, entry.node_id])

    content = f"var DOC0_INDEX = {json.dumps(index)};\n"
    (Path(app.outdir) / INDEX_FILENAME).write_text(content, encoding="utf-8")


def _write_dark_pygments(app: Sphinx, exception: Exception | None) -> None:
    """
    Write ``_static/pygments-dark.css``: the dark pygments style, scoped to
    ``[data-theme="dark"]`` and, for pages where the script that sets the
    attribute did not run, to the system preference. Sphinx itself only
    writes the stylesheet of ``pygments_style``.
    """
    if exception is not None or app.builder.format != "html":
        return

    formatter = PygmentsBridge("html", app.config.pygments_dark_style).get_formatter()
    explicit = formatter.get_style_defs('[data-theme="dark"] .highlight')
    implicit = formatter.get_style_defs(":root:not([data-theme]) .highlight")
    content = f"{explicit}\n@media (prefers-color-scheme: dark) {{\n{implicit}\n}}\n"
    static = Path(app.outdir) / "_static"
    static.mkdir(exist_ok=True)
    (static / "pygments-dark.css").write_text(content, encoding="utf-8")
