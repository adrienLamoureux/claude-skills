"""Facts about one Python, JavaScript or TypeScript file: its functions, imports and the spots the rules look at.

Pure: reads the text it is given, never git or the disk. Standard library only, Python 3.9+. code_rules.py judges.
The facts themselves are in code_model.py, the reader of JavaScript and TypeScript in code_facts_js.py."""
from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from contextlib import suppress
from itertools import chain
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_facts_js import read_script
from code_model import (CODE_SUFFIXES, SECRET, SILENCER, Facts, Function, Spot, constant_spot, function_kind,
                        is_magic, is_test_path, label, line_matches, url_spots)

__all__ = ("CODE_SUFFIXES", "Facts", "Function", "Spot", "is_test_path", "read_facts")

_SIZING = re.compile(r"(?:round|group|token_\w+)$")  # calls whose arguments are sizes or positions
# `_name`, but no dunder and none of the public underscore names of the standard library
_PRIVATE = re.compile(r"_(?!_\w*__$|(?:replace|asdict|fields|make|exit|getframe)$)\w+$")
_ENV_NAMES, _OWN = ("environ", "getenv"), ("self", "cls")
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp)


def _complexity(node: ast.AST) -> int:
    score = 1
    for child in ast.walk(node):
        if isinstance(child, ast.BoolOp):
            score += len(child.values) - 1
        elif isinstance(child, ast.comprehension):
            score += 1 + len(child.ifs)
        elif isinstance(child, _BRANCHES):
            score += 1
        elif isinstance(child, getattr(ast, "match_case", ())):
            score += not (getattr(child.pattern, "pattern", 0) is None and getattr(child.pattern, "name", 0) is None)
    return score


def _params(args: ast.arguments) -> int:
    positional = args.posonlyargs + args.args
    return len(positional) + len(args.kwonlyargs) - bool(positional and positional[0].arg in _OWN)


def _python_functions(node: ast.AST, path: str, prefix: Tuple[str, ...] = ()) -> Iterator[Function]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            continue  # no `def` inside an expression, and a long one would recurse too deep
        inner = prefix + (child.name,) if isinstance(child, _DEFS + (ast.ClassDef,)) else prefix
        if isinstance(child, _DEFS):
            yield Function(".".join(inner), child.lineno, child.end_lineno - child.lineno + 1,
                           _complexity(child), _params(child.args), function_kind(path, child.name, False))
        yield from _python_functions(child, path, inner)


def _python_imports(nodes: List[ast.AST]) -> Iterator[Spot]:
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            module = getattr(node, "module", None)  # only `from ...` has a module and a level
            stem = "." * getattr(node, "level", 0) + (f"{module}." if module else "")
            yield from (Spot(node.lineno, stem + alias.name) for alias in node.names)


def _defined(nodes: List[ast.AST]) -> set:
    stored = [n for n in nodes if isinstance(getattr(n, "ctx", None), ast.Store)]
    names = {n.name for n in nodes if isinstance(n, _DEFS + (ast.ClassDef,))}
    names |= {n.id for n in stored if isinstance(n, ast.Name)}
    return names | {n.attr for n in stored if isinstance(n, ast.Attribute) and getattr(n.value, "id", "") in _OWN}


def _private_names(nodes: List[ast.AST]) -> Iterator[Spot]:
    """Uses of another object's or module's `_name` when this file defines no such name."""
    defined = _defined(nodes)
    for node in nodes:
        used: List[str] = []
        if isinstance(node, ast.Attribute) and getattr(node.value, "id", "") not in _OWN:
            used = [node.attr]
        elif isinstance(node, ast.ImportFrom):
            used = [alias.name for alias in node.names]
        yield from (Spot(node.end_lineno, name) for name in used if _PRIVATE.match(name) and name not in defined)


def _env_reads(nodes: List[ast.AST]) -> Iterator[Spot]:
    imported = {}  # local name -> the name it has in `os`
    for node in nodes:  # ast.walk goes breadth first: an import comes before the uses it covers
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            imported.update((alias.asname or alias.name, alias.name) for alias in node.names)
        name = imported.get(getattr(node, "id", None))
        if isinstance(node, ast.Attribute) and getattr(node.value, "id", "") == "os":
            name = node.attr
        if name in _ENV_NAMES and isinstance(node.ctx, ast.Load):
            yield Spot(node.lineno, name)


def _exempt_parts(node: ast.AST) -> List[ast.AST]:
    """The nodes under `node` whose numbers are defaults, indexes, digest slices or sizing arguments."""
    if isinstance(node, ast.arguments):
        return list(chain.from_iterable(map(ast.walk, filter(None, node.defaults + node.kw_defaults))))
    values: List[Optional[ast.AST]] = []
    if isinstance(node, ast.Subscript):
        index = node.slice
        if not isinstance(index, ast.Slice):
            values = getattr(index, "elts", [index])  # `a[1, 2]` has two
        elif "digest" in ast.dump(node.value).lower():
            values = [index.lower, index.upper, index.step]
    elif isinstance(node, ast.Call) and _SIZING.match(getattr(node.func, "attr", getattr(node.func, "id", ""))):
        values = node.args + [word.value for word in node.keywords]
    return [getattr(value, "operand", value) for value in values]  # `-1` is its operand


def _python_numbers(nodes: List[ast.AST], lines: List[str]) -> Iterator[Spot]:
    exempt = set(map(id, chain.from_iterable(map(_exempt_parts, nodes))))
    bodies = chain.from_iterable(node.body for node in nodes if isinstance(node, _DEFS))
    inside = {id(n): n for n in chain.from_iterable(map(ast.walk, bodies)) if isinstance(n, ast.Constant)}
    for node in (inside[key] for key in inside if key not in exempt):
        if type(node.value) in (int, float):
            literal = lines[node.lineno - 1].encode()[node.col_offset:].decode(errors="ignore")
            if is_magic(node.value, literal):
                yield Spot(node.lineno, repr(node.value))


def _python_constants(tree: ast.Module) -> Iterator[Spot]:
    for node in (n for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        name = getattr(targets[0], "id", "")
        if len(targets) == 1 and name.isupper():
            with suppress(ValueError, TypeError):  # not a literal
                yield from constant_spot(node.lineno, name, ast.literal_eval(node.value))


def _python_silencers(source: str, nodes: List[ast.AST]) -> Iterator[Spot]:
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield from (Spot(line, label(m)) for line, m in line_matches(SILENCER, token.string, token.start[0]))
    yield from (Spot(n.lineno, "bare-except") for n in nodes if isinstance(n, ast.ExceptHandler) and n.type is None)


def _python_urls(nodes: List[ast.AST]) -> Iterator[Spot]:
    prose = {id(n.value) for n in nodes if isinstance(n, ast.Expr)}  # docstrings
    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            yield from url_spots(node.lineno, node.value.replace("\n", " "))


def _read_python(path: str, source: str):
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    spots = {"silencer": _python_silencers(source, nodes)}
    if not is_test_path(path):
        spots.update({"private-name": _private_names(nodes), "env-read": _env_reads(nodes),
                      "magic-number": _python_numbers(nodes, source.split("\n")),
                      "outside-url": _python_urls(nodes), "same-constant": _python_constants(tree)})
    return _python_functions(tree, path), _python_imports(nodes), spots


def read_facts(path: str, source: str) -> Facts:
    lines = len(source.splitlines())
    source = source.lstrip("\ufeff")
    try:
        reader = _read_python if path.endswith(".py") else read_script
        functions, imports, spots = reader(path, source)
        spots["secret"] = (Spot(line, label(m)) for line, m in line_matches(SECRET, source))
        found = {rule: tuple(sorted(items, key=lambda s: (s.line, s.subject))) for rule, items in spots.items()}
        return Facts(lines, tuple(sorted(functions, key=lambda f: f.line)), tuple(sorted(imports, key=lambda s: s.line)),
                     {rule: items for rule, items in found.items() if items})
    except (SyntaxError, ValueError, RecursionError, tokenize.TokenError) as error:
        return Facts(lines, unreadable=str(error) or type(error).__name__)
