"""Break the code on purpose, one place at a time, to see whether a proof notices.

A break of equal meaning can go unnoticed for good reason: what `look` returns is a hint, not a verdict.
Standard library only, Python 3.9+.
"""
from __future__ import annotations

import ast
import difflib
import io
import re
import time
import tokenize
from dataclasses import dataclass
from typing import Callable, Iterator, List, Sequence, Set, Tuple

from handoff import is_test_path

MAX_BREAKS, BREAKS_BUDGET_S, BREAK_TIMEOUT_S = 8, 120, 60
SCRIPT_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")

_SWAPS = {"==": "!=", "!=": "==", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}
_WORD_SWAPS = {"and": "or", "or": "and", "not": ""}
_SCRIPT_SWAPS = {"===": "!==", "!==": "===", "&&": "||", "||": "&&", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}
_SCRIPT_PLACE = re.compile(r" (===|!==|&&|\|\||<=|>=|<|>) ")
_COMMENT_STARTS = ("//", "/*", "*")
_QUOTE_OR_COMMENT = re.compile(r"""['"`]|//|/\*""")  # an operator after one of these may not be code

Place = Tuple[int, int, str, str]  # line, offset in the file, what stands there, what takes its place


@dataclass(frozen=True)
class Break:
    path: str
    line: int
    was: str
    now: str  # "": removed
    text: str  # the whole broken file


def _changed_lines(old: str, new: str) -> Set[int]:
    """The line numbers of `new` that are new or changed. Lines end at "\\n" only, as the tokenizer counts them."""
    matcher = difflib.SequenceMatcher(None, old.split("\n"), new.split("\n"), autojunk=False)
    return {line + 1 for tag, _, _, first, end in matcher.get_opcodes() if tag in ("replace", "insert")
            for line in range(first, end)}


def _replaced(text: str, place: Place) -> str:
    _, offset, was, now = place
    end = offset + len(was)
    while not now and end < len(text) and text[end] in " \t":
        end += 1
    return text[:offset] + now + text[end:]


def _parses(text: str) -> bool:
    try:
        ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def _code_tokens(text: str) -> Iterator[tokenize.TokenInfo]:
    """Operators and names outside every string: from Python 3.12 the inside of an f-string is tokens too."""
    inside = 0
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        kind = tokenize.tok_name[token.type]
        inside += kind.endswith("STRING_START") - kind.endswith("STRING_END")
        if not inside and kind in ("OP", "NAME"):
            yield token


def _python_places(text: str) -> Iterator[Place]:
    starts = [0]
    for line in text.split("\n"):
        starts.append(starts[-1] + len(line) + 1)
    for token in _code_tokens(text):
        swaps = _SWAPS if token.type == tokenize.OP else _WORD_SWAPS
        if token.string in swaps:
            row, column = token.start
            yield row, starts[row - 1] + column, token.string, swaps[token.string]


def _script_places(text: str) -> Iterator[Place]:
    """The first operator of each line that is surely code."""
    offset = 0
    for row, line in enumerate(text.split("\n"), 1):
        found = _SCRIPT_PLACE.search(line)
        if (found and not line.lstrip().startswith(_COMMENT_STARTS)
                and not _QUOTE_OR_COMMENT.search(line, 0, found.start())):
            yield row, offset + found.start(1), found.group(1), _SCRIPT_SWAPS[found.group(1)]
        offset += len(line) + 1


def _breaks(path: str, old: str, new: str, find: Callable[[str], Iterator[Place]]) -> List[Break]:
    changed = _changed_lines(old, new)
    return [Break(path, place[0], place[2], place[3], _replaced(new, place))
            for place in find(new) if place[0] in changed]


def places(path: str, old: str, new: str) -> List[Break]:
    """The breaks of the new and changed lines of one file. None in a test file or another kind of file."""
    if is_test_path(path):
        return []
    if path.endswith(SCRIPT_SUFFIXES):
        return _breaks(path, old, new, _script_places)
    if not path.endswith(".py") or not _parses(new):
        return []
    # A break that no longer parses fails every test, and so would say nothing about them.
    return [broken for broken in _breaks(path, old, new, _python_places) if _parses(broken.text)]


def spread(found: Sequence[Break], most: int = MAX_BREAKS) -> List[Break]:
    """At most `most` of `found`, evenly spread over it and always the same ones."""
    if len(found) <= most:
        return list(found)
    return [found[index * len(found) // most] for index in range(most)]


def look(run: Callable[[Break], bool], stop: Callable[[], bool], found: Sequence[Break]) -> Tuple[int, List[Break]]:
    """Try the breaks of `found`, as `spread` chose them. `run` is True when the proof still passes. Returns (tried, not
    noticed). No new run after the budget or a stop."""
    tried, unnoticed = 0, []
    deadline = time.monotonic() + BREAKS_BUDGET_S
    for broken in found:
        if stop() or time.monotonic() >= deadline:
            break
        passed = run(broken)
        if not passed and stop():
            break  # the stop may have ended this run: it says nothing
        tried += 1
        if passed:
            unnoticed.append(broken)
    return tried, unnoticed
