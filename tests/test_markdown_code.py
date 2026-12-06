"""The code blocks and code spans the documentation guards read.

Each row is a Markdown shape that a hand-written fence or code-span reader got wrong during review. The rows
pin what the guards rely on, so that a markdown-it-py release that reads one differently fails here.
"""

import pytest

from tests.markdown_code import CodeBlock, CodeSpan, code_blocks, code_spans

_BLOCK_ROWS = [
    ("plain fence", "text\n\n```bash\nrun --a\n```\n", [(4, "bash", ("run --a",))]),
    ("fence without an info string", "```\nrun\n```\n", [(2, "", ("run",))]),
    ("empty fence", "```bash\n```\n", [(2, "bash", ())]),
    ("tilde fence", "~~~bash\nrun\n~~~\n", [(2, "bash", ("run",))]),
    ("fence in a block quote", "> ```bash\n> run\n> ```\n", [(2, "bash", ("run",))]),
    ("tilde fence in a block quote", "> ~~~bash\n> run\n> ~~~\n", [(2, "bash", ("run",))]),
    ("fence in a list item", "1. step\n\n   ```bash\n   run\n   ```\n", [(4, "bash", ("run",))]),
    ("tilde fence in a list item", "1. step\n\n   ~~~bash\n   run\n   ~~~\n", [(4, "bash", ("run",))]),
    ("fence right after a list marker", "- ```bash\n  run\n  ```\n", [(2, "bash", ("run",))]),
    (
        "a quoted line keeps its own redirection",
        "> ```bash\n> run \\\n> > out.txt\n> ```\n",
        [(2, "bash", ("run \\", "> out.txt"))],
    ),
    (
        "an unclosed quoted fence ends with its block quote",
        "> ```yaml\n> a: 1\n\n```bash\nrun\n```\n",
        [(2, "yaml", ("a: 1",)), (5, "bash", ("run",))],
    ),
    (
        "a shorter fence does not close a longer one",
        "````bash\nrun\n```\nstill code\n````\n",
        [(2, "bash", ("run", "```", "still code"))],
    ),
    (
        "a closing fence carries no info string",
        "```bash\nrun\n```yaml\nstill code\n```\n",
        [(2, "bash", ("run", "```yaml", "still code"))],
    ),
    ("an unclosed fence runs to the end", "```bash\nrun\n\nlast\n", [(2, "bash", ("run", "", "last"))]),
    ("indented block", "text\n\n    run --a\n    run --b\n", [(3, None, ("run --a", "run --b"))]),
    ("three backticks inside a code span open nothing", "Write ```` ``` ```` to open a fence.\n", []),
]

_SPAN_ROWS = [
    ("span in a paragraph", "one\n\nuse `run --a` now\n", [(3, "run --a")]),
    (
        "span that wraps across lines",
        "Pull `podman pull\nexample.com/app:1` now.\n",
        [(1, "podman pull example.com/app:1")],
    ),
    ("span holding backticks", "Write ```` ``` ```` here.\n", [(1, "```")]),
    ("span in a heading", "## The `app` image\n", [(1, "app")]),
    ("span in a list item", "- one\n- `app:1`\n", [(2, "app:1")]),
    ("span in a block quote", "> see `app:1`\n", [(1, "app:1")]),
    ("span in a link", "[`app:1`](https://example.com)\n", [(1, "app:1")]),
    ("spans in a table row", "| a | b |\n| --- | --- |\n| `x:1` | `y:2` |\n", [(3, "x:1"), (3, "y:2")]),
    ("an escaped pipe in a table cell", "| a |\n| --- |\n| `x \\| y` |\n", [(3, "x | y")]),
    ("a fence is not a span", "```bash\nrun `x`\n```\n", []),
    ("an escaped backtick opens no span", "not \\`code\\` here\n", []),
]


@pytest.mark.parametrize("text, expected", [row[1:] for row in _BLOCK_ROWS], ids=[row[0] for row in _BLOCK_ROWS])
def test_code_blocks(text, expected):
    assert code_blocks(text) == [CodeBlock(*block) for block in expected]


@pytest.mark.parametrize("text, expected", [row[1:] for row in _SPAN_ROWS], ids=[row[0] for row in _SPAN_ROWS])
def test_code_spans(text, expected):
    assert code_spans(text) == [CodeSpan(*span) for span in expected]
