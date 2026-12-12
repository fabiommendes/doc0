"""
A maturin project whose Python package sits in the project root, next to
``Cargo.toml``, with no ``python-source``.
"""

from ._core import multiply

__all__ = ["multiply"]
