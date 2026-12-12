"""
A module whose ``__all__`` has no ``#:`` sections.
"""

__all__ = ["slugify", "unslugify", "SEPARATOR"]

SEPARATOR = "-"


def slugify(text: str) -> str:
    """Turn ``text`` into a URL-friendly slug."""
    return text.lower().replace(" ", SEPARATOR)


def unslugify(slug: str) -> str:
    """Undo ``slugify``, as far as possible."""
    return slug.replace(SEPARATOR, " ")
