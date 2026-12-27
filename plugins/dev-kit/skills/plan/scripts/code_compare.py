"""What in the new code is new or worse than in the old: one rule after another over a Change.

Pure: never git or the disk. Standard library only, Python 3.9+. code_rules.py reads the trees and reports."""
from __future__ import annotations

import posixpath
import re
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from itertools import chain, filterfalse, takewhile
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_facts import Function, Spot, is_test_path, read_facts
from code_model import SECRET, label, line_matches
from code_policy import (COPIED_LINES, LIMIT_NAMES, POLICY_FILE, RULES, WARNS_IN_TESTS, Policy, is_config, layer_spots,
                         resolve)

Tree = Dict[str, str]      # repo path -> text: checked code files, and ".quality.json" when present

_MEASURES = (("lines", "function-length"), ("complexity", "complexity"), ("params", "params"))
_COPIED_CHARS = 90          # a shorter block is too plain to be called a copy
_REASON_LINE = re.compile(r"\bline (\d+)")  # in the reason a file is unreadable; the last one is where
_KEY_BODY = re.compile(r"[A-Za-z0-9+/]{32,}")  # a line of the key under a private-key header


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    subject: str
    value: int             # the measure, or how many uses in this file
    limit: int             # 0 for counted rules
    was: int               # same measure in the old code, 0 when new
    new_uses: int = field(default=1, compare=False)  # what it adds to a count; not part of the finding itself

    @property
    def key(self) -> str:
        return f"{self.rule}:{self.path}:{self.subject}"

    @property
    def level(self) -> str:
        in_tests = self.rule in WARNS_IN_TESTS and (is_test_path(self.path) or is_test_path(self.subject))
        return "warn" if in_tests else RULES[self.rule]

    def text(self) -> str:
        return f"{self.key} (line {self.line}): {self.value}, limit {self.limit}, was {self.was}"

    def as_dict(self) -> Dict[str, object]:
        shown = {name: value for name, value in asdict(self).items() if name != "new_uses"}
        return {**shown, "key": self.key, "level": self.level, "text": self.text()}


def _same_copies(tree: Tree, policy: Policy) -> Iterator[str]:
    """The members of a group of copies that are identical to its first one."""
    for first, *others in policy.copies:
        yield from (path for path in others if path in tree and tree[path] == tree.get(first))


class Change:
    """Two trees and what differs between them."""

    def __init__(self, old: Tree, new: Tree, policy: Policy) -> None:
        self.old, self.new, self.policy = old, new, policy
        self.read = lru_cache(maxsize=None)(read_facts)
        self.skipped = {POLICY_FILE, *_same_copies(new, policy)}
        self.present, self.earlier = self._judged(new), self._judged(old)
        self.fresh = [path for path in self.present if old.get(path) != new[path]]   # added or changed
        self.stale = [path for path in self.earlier if new.get(path) != old[path]]   # removed or changed

    def _judged(self, tree: Tree) -> List[str]:
        return [path for path in sorted(tree) if path not in self.skipped]

    def former(self, path: str) -> str:
        """The old path of a file: itself, or the removed file it was renamed from; "" when it is new."""
        if path in self.old:
            return path
        removed = [other for other in self.stale if other not in self.new]
        same = [other for other in removed if self.old[other] == self.new[path]]
        named = [other for other in removed if posixpath.basename(other) == posixpath.basename(path)]
        return same[0] if same else named[0] if len(named) == 1 else ""

    def was_unreadable(self, path: str) -> bool:
        old = self.former(path)
        return bool(old and self.read(old, self.old[old]).unreadable)


def _file_lengths(change: Change) -> Iterator[Finding]:
    cap = change.policy.limits["file"]
    for path in change.fresh:
        lines = change.read(path, change.new[path]).lines
        old = change.former(path)
        was = len(change.old[old].splitlines()) if old else 0
        if lines > cap and lines > was:
            yield Finding("file-length", path, 1, "file", lines, cap, was)


def _length(function: Function) -> int:
    return function.lines


def _moved_as(name: str) -> str:
    """What a moved function is known by: its last name part, or all of it for `<arrow>` and dunder names."""
    last = name.rsplit(".", 1)[-1]
    return name if last == "<arrow>" or (last.startswith("__") and last.endswith("__")) else last


def _paired(change: Change) -> Iterator[Tuple[str, Function, Optional[Function]]]:
    """Each function of a new or changed file with the one it was before, None when it is new.

    A file whose old text was unreadable is left out: its old functions are unknown, so none could be told from a
    new one, and no function rule judges it in this change."""
    before: Dict[Tuple[str, str], List[Function]] = defaultdict(list)
    for path in change.stale:
        for function in sorted(change.read(path, change.old[path]).functions, key=_length):
            before[path, function.name].append(function)  # longest last: pop() takes it
    unmatched: List[Tuple[str, Function]] = []
    for path in filterfalse(change.was_unreadable, change.fresh):
        for function in sorted(change.read(path, change.new[path]).functions, key=_length, reverse=True):
            if before.get((path, function.name)):
                yield path, function, before[path, function.name].pop()
            else:
                unmatched.append((path, function))
    gone: Dict[str, List[Function]] = defaultdict(list)   # what disappeared from its place, to be found elsewhere
    for (_, name), left in before.items():
        gone[_moved_as(name)] = sorted(gone[_moved_as(name)] + left, key=_length)
    for path, function in sorted(unmatched, key=lambda item: -item[1].lines):
        moved = gone.get(_moved_as(function.name))
        yield path, function, moved.pop() if moved else None


def _functions(change: Change) -> Iterator[Finding]:
    for path, now, before in _paired(change):
        for measure, rule in _MEASURES:
            name = LIMIT_NAMES.get((now.kind, measure))
            if name == "complexity" and not path.endswith(".py"):
                name = "script_complexity"
            value, was = getattr(now, measure), getattr(before, measure, 0)
            if name and value > change.policy.limits[name] and value > was:
                yield Finding(rule, path, now.line, now.name, value, change.policy.limits[name], was)


def _spots(change: Change, path: str, tree: Tree) -> Dict[Tuple[str, str], List[int]]:
    """(rule, subject) -> its lines, for the counted rules in one file of `tree`."""
    facts = change.read(path, tree[path])
    found: Dict[str, Iterable[Spot]] = dict(facts.spots)
    for elsewhere in ("same-constant", "secret"):  # these two are judged by their value, below
        found.pop(elsewhere, None)
    if is_config(path, change.policy):
        found.pop("env-read", None)
        found.pop("outside-url", None)
    found["layer"] = layer_spots(path, facts.imports, tree, change.policy)
    lines: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    for rule, spots in found.items():
        for spot in spots:
            lines[rule, spot.subject].append(spot.line)
    return lines


def _identity(text: str, found: re.Match) -> str:
    """What makes this secret this one: its text, and for a private key the long lines under its header."""
    if found.lastgroup != "private_key":
        return found.group()
    end = text.find("-----END", found.end())
    if end > 0:
        return found.group() + "".join(_KEY_BODY.findall(text[found.end():end]))
    first, *rest = text[found.end():].split("\n")  # no end line: the long lines that follow the header
    runs = chain([_KEY_BODY.findall(first)], takewhile(bool, map(_KEY_BODY.findall, rest)))
    return found.group() + "".join(chain.from_iterable(runs))


def _secret_uses(change: Change, path: str, tree: Tree) -> Dict[Tuple[str, str], List[int]]:
    """(kind, the secret itself) -> its lines. For comparing in memory only: no finding may hold the second."""
    lines: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    for line, match in line_matches(SECRET, tree[path]):
        lines[label(match), _identity(tree[path], match)].append(line)
    return lines


def _risen_uses(change: Change, uses: Callable) -> Iterator[Tuple[str, tuple, List[int], int, int]]:
    """(path, key, its lines, uses before, new uses) of each key of `uses` that rose both in its file and in
    the whole tree, so that moving code is free."""
    before = {path: uses(change, path, change.old) for path in change.stale}
    after = {path: uses(change, path, change.new) for path in change.fresh}
    rise: Counter = Counter()  # unchanged files count the same on both sides
    for sign, side in ((1, after), (-1, before)):
        for spots in side.values():
            rise.update({key: sign * len(lines) for key, lines in spots.items()})
    uncounted = dict(rise)  # moved uses are not new: all findings of a key add up to the tree's rise
    for path, spots in after.items():
        old = before.get(change.former(path), {})
        for key, lines in spots.items():
            was = len(old.get(key, ()))
            if len(lines) > was and rise[key] > 0:
                new_uses = min(len(lines) - was, uncounted[key])
                uncounted[key] -= new_uses
                yield path, key, lines, was, new_uses


def _counted(change: Change) -> Iterator[Finding]:
    for path, (rule, subject), lines, was, new_uses in _risen_uses(change, _spots):
        yield Finding(rule, path, min(lines), subject, len(lines), 0, was, new_uses)


def _kind_uses(text: str, kind: str) -> int:
    return sum(label(match) == kind for match in SECRET.finditer(text))


def _secrets(change: Change) -> Iterator[Finding]:
    """A secret that was not there, even when another of its kind left. One finding per file and kind."""
    added: Dict[Tuple[str, str], List[Tuple[int, int]]] = defaultdict(list)  # (path, kind) -> (line, new uses)
    for path, (kind, _), lines, _, new_uses in _risen_uses(change, _secret_uses):
        added[path, kind].append((min(lines), new_uses))
    for (path, kind), found in added.items():
        old = change.former(path)
        was = _kind_uses(change.old[old], kind) if old else 0
        lines, uses = zip(*found)
        yield Finding("secret", path, min(lines), kind, _kind_uses(change.new[path], kind), 0, was, sum(uses))


def _graph(change: Change, tree: Tree, paths: Sequence[str]) -> Dict[str, Dict[str, int]]:
    """path -> {imported path: line of its first import}."""
    graph: Dict[str, Dict[str, int]] = {}
    for path in paths:
        graph[path] = {}
        for spot in change.read(path, tree[path]).imports:
            target = resolve(path, spot.subject, tree)
            if target:
                graph[path].setdefault(target, spot.line)
    return graph


def _walk(graph: Mapping[str, Iterable[str]], start: str, seen: Set[str]) -> List[str]:
    """The nodes reached from `start` and not yet seen, each after those it leads to."""
    if start in seen:
        return []
    seen.add(start)
    stack, done = [(start, iter(graph.get(start, ())))], []
    while stack:
        node, rest = stack[-1]
        ahead = next((other for other in rest if other not in seen), None)
        if ahead is None:
            stack.pop()
            done.append(node)
        else:
            seen.add(ahead)
            stack.append((ahead, iter(graph.get(ahead, ()))))
    return done


def _groups(graph: Mapping[str, Iterable[str]]) -> List[FrozenSet[str]]:
    """The strongly connected groups of two files or more (Kosaraju, without recursion)."""
    seen: Set[str] = set()
    order = [node for start in graph for node in _walk(graph, start, seen)]
    back: Dict[str, List[str]] = defaultdict(list)
    for node, targets in graph.items():
        for target in targets:
            back[target].append(node)
    seen = set()
    groups = (frozenset(_walk(back, start, seen)) for start in reversed(order))
    return [group for group in groups if len(group) > 1]


def _cycles(change: Change) -> Iterator[Finding]:
    graph = _graph(change, change.new, change.present)
    groups = _groups(graph)
    older = _groups(_graph(change, change.old, change.earlier)) if groups else []
    for group in groups:
        if not any(group <= old for old in older):
            members = sorted(group)
            line = min(line for target, line in graph[members[0]].items() if target in group)
            names = "+".join(map(posixpath.basename, members))
            yield Finding("import-cycle", members[0], line, names, len(members), 0, 0)


def _normalised(line: str) -> str:
    line = line.strip()
    return "" if line.startswith(("#", "//", "/*", "*")) else " ".join(line.split())


def _blocks(text: str) -> Iterator[Tuple[int, int, tuple]]:
    """(index among the normalised lines, line, block of COPIED_LINES of them) of each block long enough."""
    numbered = ((number, _normalised(raw)) for number, raw in enumerate(text.splitlines(), 1))
    kept = [(number, line) for number, line in numbered if line]
    for at in range(len(kept) - COPIED_LINES + 1):
        block = tuple(line for _, line in kept[at:at + COPIED_LINES])
        if sum(map(len, block)) >= _COPIED_CHARS:
            yield at, kept[at][0], block


def _places(tree: Tree, paths: Sequence[str], wanted: Optional[Set] = None) -> Dict[tuple, list]:
    """Block -> (path, index, line) of each separate occurrence."""
    places: Dict[tuple, list] = defaultdict(list)
    for path in paths:
        for at, line, block in _blocks(tree[path]):
            if wanted is not None and block not in wanted:
                continue
            last = places[block][-1] if places[block] else None
            if not last or last[0] != path or at - last[1] >= COPIED_LINES:  # overlapping is not a copy
                places[block].append((path, at, line))
    return places


def _risen(change: Change, found: list, before: list) -> list:
    """The occurrences in new or changed files that hold the block more often than before."""
    was, now = Counter(place[0] for place in before), Counter(place[0] for place in found)
    return [p for p in found if p[0] in change.fresh and now[p[0]] > was[change.former(p[0])]]


def _source(found: list, risen: list) -> tuple:
    """The occurrence the others copy: one that did not rise, among product files when two or more hold the block
    (a copy between two of those blocks, whatever a test file also holds)."""
    product = [place for place in found if not is_test_path(place[0])]
    pool = product if len(product) > 1 else found
    return next((place for place in pool if place not in risen), pool[0])


def _copied(change: Change) -> Dict[Tuple[str, str], list]:
    """(path, path it copies) -> (index, line) of each block that is now there more often than before."""
    before = _places(change.old, change.stale)
    after = _places(change.new, change.fresh)
    rose = {block for block, found in after.items() if len(found) > len(before.get(block, ()))}
    pairs: Dict[Tuple[str, str], list] = defaultdict(list)
    for block, found in _places(change.new, change.present, rose).items():
        risen = _risen(change, found, before.get(block, []))
        source = _source(found, risen)
        for path, at, line in (place for place in risen if place != source):
            pairs[path, source[0]].append((at, line))
    return pairs


def _copies(change: Change) -> Iterator[Finding]:
    for (path, other), starts in _copied(change).items():
        starts.sort()
        first = 0
        for end in range(1, len(starts) + 1):
            if end == len(starts) or starts[end][0] != starts[end - 1][0] + 1:  # adjoining blocks are one finding
                lines = starts[end - 1][0] - starts[first][0] + COPIED_LINES
                yield Finding("copied-block", path, starts[first][1], other, lines, 0, 0)
                first = end


def _constants(change: Change, tree: Tree, paths: Sequence[str]) -> Dict[str, Dict[str, int]]:
    """NAME=literal -> {path: line}."""
    found: Dict[str, Dict[str, int]] = defaultdict(dict)
    for path in paths:
        for spot in change.read(path, tree[path]).spots.get("same-constant", ()):
            found[spot.subject][path] = spot.line
    return found


def _same_constants(change: Change) -> Iterator[Finding]:
    before = _constants(change, change.old, change.stale)
    after = _constants(change, change.new, change.fresh)
    everywhere = _constants(change, change.new, change.present)
    for subject, places in after.items():
        old, total = before.get(subject, {}), len(everywhere[subject])
        if total > 1 and len(places) > len(old):
            path = min(set(places) - set(old))
            name = subject.split("=", 1)[0]
            yield Finding("same-constant", path, places[path], name, total, 0, total - len(places) + len(old))


def _unreadable(change: Change) -> Iterator[Finding]:
    for path in change.fresh:
        reason = change.read(path, change.new[path]).unreadable
        if reason and not change.was_unreadable(path):
            line = int((_REASON_LINE.findall(reason) or ["1"])[-1])
            yield Finding("unreadable", path, line, "file", 1, 0, 0)


def _policy_change(change: Change) -> Iterator[Finding]:
    if change.old.get(POLICY_FILE) != change.new.get(POLICY_FILE):
        yield Finding("policy", POLICY_FILE, 1, "file", 1, 0, 0)


CHECKS = (_file_lengths, _functions, _counted, _secrets, _cycles, _copies, _same_constants, _unreadable, _policy_change)
