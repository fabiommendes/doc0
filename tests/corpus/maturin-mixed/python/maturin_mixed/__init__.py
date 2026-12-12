"""
A mixed Python and Rust project: the Python package re-exports the Rust
extension.
"""

from ._core import add

__all__ = ["add"]
