"""
Pygments styles of the doc0 theme: the light and dark palettes of
``static/doc0.css`` applied to code blocks.
"""

from __future__ import annotations

from pygments.style import Style
from pygments.token import (
    Comment,
    Error,
    Generic,
    Keyword,
    Name,
    Number,
    Operator,
    String,
    Token,
)


class Doc0Light(Style):  # type: ignore[misc]
    """
    Light palette: keywords in the accent color, strings in green.
    """

    background_color = "#f5f6f7"
    highlight_color = "#fbe9a6"
    styles = {
        Token: "#1d1f22",
        Comment: "italic #555b62",
        Keyword: "#006a94",
        Keyword.Constant: "#006a94",
        Operator.Word: "#006a94",
        Name.Builtin: "#005a7d",
        Name.Function: "bold #1d1f22",
        Name.Class: "bold #1d1f22",
        Name.Decorator: "#555b62",
        Name.Exception: "#8a3b00",
        String: "#3a6a38",
        Number: "#7a4a00",
        Generic.Prompt: "#555b62",
        Generic.Output: "#555b62",
        Generic.Heading: "bold",
        Generic.Subheading: "bold",
        Generic.Deleted: "#a00000",
        Generic.Inserted: "#1f6a1f",
        Generic.Error: "#a00000",
        Generic.Emph: "italic",
        Generic.Strong: "bold",
        Generic.Traceback: "#a00000",
        Error: "border:#a00000",
    }


class Doc0Dark(Style):  # type: ignore[misc]
    """
    Dark palette, the counterpart of ``Doc0Light``.
    """

    background_color = "#1f2327"
    highlight_color = "#5a4a12"
    styles = {
        Token: "#dde0e4",
        Comment: "italic #a2a9b1",
        Keyword: "#72c1db",
        Keyword.Constant: "#72c1db",
        Operator.Word: "#72c1db",
        Name.Builtin: "#9bd3e6",
        Name.Function: "bold #eef0f2",
        Name.Class: "bold #eef0f2",
        Name.Decorator: "#a2a9b1",
        Name.Exception: "#e8b066",
        String: "#98c992",
        Number: "#e8b066",
        Generic.Prompt: "#a2a9b1",
        Generic.Output: "#a2a9b1",
        Generic.Heading: "bold",
        Generic.Subheading: "bold",
        Generic.Deleted: "#ff8f8f",
        Generic.Inserted: "#98c992",
        Generic.Error: "#ff8f8f",
        Generic.Emph: "italic",
        Generic.Strong: "bold",
        Generic.Traceback: "#ff8f8f",
        Error: "border:#ff8f8f",
    }
