"""The checks of a corrected test that need its text alone: test names, assertions, skip words and changed lines.

What is done with them is proof_repair.py's. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import ast
import difflib
import re
import unicodedata
from collections import Counter
from typing import Iterator, Tuple

JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")
SKIP_WORDS = ("skip", "skipIf", "skipUnless", "skipTest", "SkipTest", "expectedFailure", "runIf", "xit", "xtest",
              "xdescribe")
SKIP_ATTRS = ("only", "todo", "fails")  # as in `it.only`

_JS_STRING = r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"""
_JS_TOKEN = re.compile(rf"({_JS_STRING})|//[^\n]*|/\*.*?\*/", re.S)  # a string, or a comment
_JS_NAME = re.compile(  # the first argument of it( / test(, and of the call after a table: it.each(rows)("name", ...)
    rf"(?<![\w.$])(?:it|test)(?:\.\w+)*\s*\(\s*({_JS_STRING}|[^,)\n]*)|\)\s*\(\s*({_JS_STRING})\s*,")
_JS_ASSERT = re.compile(r"(?<![\w$])expect(?:\.(?:soft|poll))?\s*\(")
_JS_SKIP = re.compile(rf"(?<![\w$])(?:{'|'.join(SKIP_WORDS)})(?![\w$])|\.(?:{'|'.join(SKIP_ATTRS)})(?![\w$])")


def _python_names(node: ast.AST, above: str = "") -> Iterator[str]:
    """Classes and `test*` functions, each under all that holds it: a test moved elsewhere is another test."""
    for child in ast.iter_child_nodes(node):
        inner = above
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            inner = f"{above}{child.name}."
            if isinstance(child, ast.ClassDef) or child.name.startswith("test"):
                yield inner
        yield from _python_names(child, inner)


def _word(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return node.name if isinstance(node, ast.alias) else ""


def _asserts(node: ast.AST) -> bool:
    call = node.func if isinstance(node, ast.Call) else None
    return isinstance(node, ast.Assert) or (isinstance(call, ast.Attribute) and call.attr.startswith("assert"))


def _skips(node: ast.AST) -> bool:
    return _word(node) in SKIP_WORDS or (isinstance(node, ast.Attribute) and node.attr in SKIP_ATTRS)


def _python(text: str) -> Tuple[Counter, int, int]:
    """(test names, assertions, skips) of a test file."""
    tree = ast.parse(text.encode("utf-8"))  # as bytes: a `coding:` line then counts, as when Python runs the file
    nodes = list(ast.walk(tree))
    return Counter(_python_names(tree)), sum(map(_asserts, nodes)), sum(map(_skips, nodes))


def _javascript(text: str) -> Tuple[Counter, int, int]:
    code = _JS_TOKEN.sub(lambda found: found.group(1) or " ", text)  # a commented-out test is gone
    bare = _JS_TOKEN.sub(lambda found: '""' if found.group(1) else " ", text)  # and a quoted `expect(` is none
    names = Counter(first or later for first, later in _JS_NAME.findall(code))
    return names, len(_JS_ASSERT.findall(bare)), len(_JS_SKIP.findall(bare))


def weaker(path: str, old: str, new: str) -> str:
    """Why the new text of a test file may demand less than the old one; "" when nothing shows it. SyntaxError when
    Python cannot read it."""
    measure = _python if path.endswith(".py") else _javascript if path.endswith(JS_SUFFIXES) else None
    if measure is None:
        return "this kind of file cannot be checked"
    names, asserts, skips = measure(old)
    new_names, new_asserts, new_skips = measure(new)
    if not names:
        return "no test was found in it"
    if names - new_names:
        return "a test is missing from it"
    if new_asserts < asserts:
        return "it has fewer assertions"
    return "it skips or narrows more than before" if new_skips > skips else ""


def difference(path: str, old: str, new: str) -> Tuple[int, str, str]:
    """(lines taken out and put in, their text, the diff)."""
    before, after = old.splitlines(keepends=True), new.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    edits = [edit for edit in matcher.get_opcodes() if edit[0] != "equal"]
    count = sum(i2 - i1 + j2 - j1 for _, i1, i2, j1, j2 in edits)
    touched = "".join(line for _, i1, i2, j1, j2 in edits for line in (*before[i1:i2], *after[j1:j2]))
    shown = difflib.unified_diff(before, after, f"old/{path}", f"new/{path}")
    return count, touched, "".join(line if line.endswith("\n") else f"{line}\n" for line in shown)


def hidden(char: str) -> bool:
    """A character that a diff would not show as what it is: a bare return starts a line that reads as none."""
    return char in "\u2028\u2029" or (char not in "\n\t" and unicodedata.category(char).startswith("C"))
