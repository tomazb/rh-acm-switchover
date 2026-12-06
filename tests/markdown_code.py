"""Code in a Markdown document, as a CommonMark parser reads it.

The documentation guards check commands and image references that appear in code. Which text is code is
CommonMark's decision: a fence inside a block quote or a list item, a tilde fence, the length of a closing
fence, where an unclosed fence ends, a code span that wraps across lines. The guards take that from
markdown-it-py instead of re-implementing it. GitHub's table rule is on, so a code span in a table cell is
read per cell.

Not read: code written as raw HTML (`<pre>`, `<code>`).
"""

from __future__ import annotations

from typing import NamedTuple

from markdown_it import MarkdownIt

_PARSER = MarkdownIt("commonmark").enable("table")


class CodeBlock(NamedTuple):
    """A fenced or indented code block."""

    line: int  # 1-based line number of the first content line
    info: str | None  # a fence's info string, "" when it has none; None for an indented block
    lines: tuple[str, ...]  # the content, without block-quote markers and list indentation


class CodeSpan(NamedTuple):
    """An inline code span."""

    line: int  # 1-based line number where the paragraph, heading or table row holding the span starts
    text: str  # the content; a line break inside the span reads as a space


def code_blocks(text: str) -> list[CodeBlock]:
    """Every fenced and indented code block of `text`, in document order."""
    blocks = []
    for token in _PARSER.parse(text):
        if token.type not in ("fence", "code_block"):
            continue
        lines = tuple(token.content.removesuffix("\n").split("\n")) if token.content else ()
        if token.type == "fence":
            blocks.append(CodeBlock(token.map[0] + 2, token.info.strip(), lines))
        else:
            blocks.append(CodeBlock(token.map[0] + 1, None, lines))
    return blocks


def code_spans(text: str) -> list[CodeSpan]:
    """Every inline code span of `text`, in document order."""
    return [
        CodeSpan(token.map[0] + 1, child.content)
        for token in _PARSER.parse(text)
        if token.type == "inline"
        for child in token.children or ()
        if child.type == "code_inline"
    ]
