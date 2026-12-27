"""The limits and levels of the code rules, a product's .quality.json, and where its files and imports stand in it.

Pure: never git or the disk. Standard library only, Python 3.9+. code_rules.py judges a change with it."""
from __future__ import annotations

import json
import posixpath
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Container, Iterable, Iterator, Mapping, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_model import CODE_SUFFIXES, Spot, is_test_path

POLICY_FILE = ".quality.json"
LIMITS = {"file": 500, "function": 50, "ui_function": 100, "test_function": 80,
          "complexity": 10, "script_complexity": 15, "params": 7}  # script: JavaScript and TypeScript, tests too
COPIED_LINES = 6            # not changeable per product
RULES = {
    "file-length": "block", "function-length": "block", "complexity": "block", "params": "block",
    "private-name": "block", "import-cycle": "block", "copied-block": "block", "silencer": "block",
    "secret": "block", "layer": "block", "policy": "block", "unreadable": "block",
    "magic-number": "warn", "env-read": "warn", "outside-url": "warn", "same-constant": "warn",
}
WARNS_IN_TESTS = frozenset({"copied-block"})  # these only warn when either of their two files is a test
# (kind of function, measure) -> the limit it is held to; what is not here is not limited. In a script
# "complexity" stands for "script_complexity".
LIMIT_NAMES = {
    ("function", "lines"): "function", ("ui", "lines"): "ui_function", ("test", "lines"): "test_function",
    ("function", "complexity"): "complexity", ("ui", "complexity"): "complexity",
    ("test", "complexity"): "complexity", ("function", "params"): "params",
}
_VERSION = 1
_NAMED_LAYERS = 3   # more are not named in an order, which may grow by so many words only
_ATOMS = ("atoms", "molecules", "organisms", "templates", "pages")  # lowest first
_CONFIG_NAMES = ("config", "settings")
_SCRIPT_SUFFIXES = tuple(suffix for suffix in CODE_SUFFIXES if suffix != ".py")


class RulesError(Exception):
    """A bad policy, revision or repository: nothing could be judged."""


@dataclass(frozen=True)
class Layer:
    name: str
    paths: Tuple[str, ...]
    forbid: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    limits: Mapping[str, int] = field(default_factory=lambda: dict(LIMITS))
    config_modules: Tuple[str, ...] = ()
    layers: Tuple[Layer, ...] = ()       # top first
    atomic: str = ""
    copies: Tuple[Tuple[str, ...], ...] = ()


def _require(ok: object, what: str) -> None:
    if not ok:
        raise RulesError(f"{POLICY_FILE}: {what}")


def _object(value: object, keys: Iterable[str], what: str) -> dict:
    _require(isinstance(value, dict), f"{what} must be an object")
    unknown = sorted(set(value) - set(keys))
    _require(not unknown, f"{what}: unknown key {', '.join(unknown)}")
    return value


def _texts(value: object, what: str) -> Tuple[str, ...]:
    good = isinstance(value, list) and all(isinstance(item, str) and item for item in value)
    _require(good, f"{what} must be a list of texts")
    return tuple(value)


def _path(value: object, what: str, folders: bool) -> str:
    """An exact file or, where `folders` allows it, `folder/**`; never absolute, never through `..`."""
    _require(isinstance(value, str), f"{what} must be a path")
    stem = value[:-len("/**")] if folders and value.endswith("/**") else value
    good = stem and not stem.startswith("/") and ".." not in stem.split("/") and "*" not in stem
    _require(good, f"{what}: bad path {value!r}")
    return value


def _paths(value: object, what: str, folders: bool = True) -> Tuple[str, ...]:
    return tuple(_path(item, what, folders) for item in _texts(value, what))


def _limits(value: object) -> dict:
    given = _object(value, LIMITS, "limits")
    _require(all(type(number) is int and number > 0 for number in given.values()), "limits must be above 0")
    return {**LIMITS, **given}


def _layers(value: object) -> Tuple[Layer, ...]:
    _require(isinstance(value, list), "layers must be a list")
    layers = []
    for item in value:
        given = _object(item, ("name", "paths", "forbid"), "a layer")
        name = given.get("name")
        _require(isinstance(name, str) and name, "a layer needs a name")
        layers.append(Layer(name, _paths(given.get("paths"), "paths"), _texts(given.get("forbid", []), "forbid")))
    return tuple(layers)


def _copies(value: object) -> Tuple[Tuple[str, ...], ...]:
    _require(isinstance(value, list), "copies must be a list")
    groups = tuple(_paths(group, "copies", False) for group in value)
    _require(all(len(group) > 1 for group in groups), "each group of copies needs two files")
    return groups


_READERS: Mapping[str, Callable] = {
    "limits": _limits, "layers": _layers, "copies": _copies,
    "config_modules": lambda value: _paths(value, "config_modules"),
    "atomic": lambda value: _path(value, "atomic", False).rstrip("/"),
}


def load_policy(text: Optional[str]) -> Policy:
    if text is None:
        return Policy()
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except (ValueError, RecursionError) as error:
        raise RulesError(f"{POLICY_FILE}: {error}") from error
    given = dict(_object(data, ("version", *_READERS), "the file"))
    version = given.pop("version", None)
    _require(type(version) is int and version == _VERSION, f"version must be {_VERSION}")
    return Policy(**{key: _READERS[key](value) for key, value in given.items()})


def prompt_lines(policy: Optional[Policy] = None) -> Tuple[str, ...]:
    """The rules as an order to a model tells them."""
    policy = policy or Policy()
    limits = policy.limits
    lines = (
        f"Files have at most {limits['file']} lines; functions {limits['function']}, React components and hooks "
        f"{limits['ui_function']}, test functions {limits['test_function']}.",
        f"Complexity at most {limits['complexity']} (TypeScript {limits['script_complexity']}), "
        f"parameters at most {limits['params']}.",
        "No `noqa`, `type: ignore`, `eslint-disable`, `ts-ignore` or skipped test.",
        "Never use another module's `_private` names, copy code, or make imports circular.",
        "Old code over a limit may stay, not grow.",
    )
    if len(policy.layers) > _NAMED_LAYERS:
        return lines + (f"Import only downwards, in the `layers` order of `{POLICY_FILE}`.",)
    order = [", ".join(layer.name for layer in policy.layers), f"{_ATOMS[-1]} to {_ATOMS[0]}" if policy.atomic else ""]
    declared = "; ".join(filter(None, order))
    return lines + ((f"Import only downwards: {declared}.",) if declared else ())


def _matches(path: str, entries: Iterable[str]) -> bool:
    return any(path == entry or (entry.endswith("/**") and path.startswith(entry[:-2])) for entry in entries)


def is_config(path: str, policy: Policy) -> bool:
    if policy.config_modules:
        return _matches(path, policy.config_modules)
    return posixpath.basename(path).split(".")[0] in _CONFIG_NAMES


def _python_candidates(path: str, spec: str) -> Iterator[str]:
    """The files `spec` may name, the longest dotted prefix first."""
    dots = len(spec) - len(spec.lstrip("."))
    parts = [part for part in spec[dots:].split(".") if part]
    folder = path.split("/")[:-1]
    roots = [folder[:max(0, len(folder) - dots + 1)]] if dots else [[], ["src"], folder]
    shortest = 0 if dots else 1  # `from . import x` may name the package itself
    for size in range(len(parts), shortest - 1, -1):
        for root in roots:
            stem = "/".join(root + parts[:size])
            if size:
                yield f"{stem}.py"
            yield posixpath.join(stem, "__init__.py")


def _script_candidates(path: str, spec: str) -> Iterator[str]:
    folder = path.split("/")[:-1]
    if spec.startswith("."):
        base = posixpath.normpath(posixpath.join("/".join(folder), spec))
    elif spec.startswith("@/") and "src" in folder:
        nearest = len(folder) - folder[::-1].index("src")
        base = "/".join(folder[:nearest] + [spec[len("@/"):]])
    else:
        return
    yield base
    yield from (base + suffix for suffix in _SCRIPT_SUFFIXES)
    index = posixpath.normpath(posixpath.join(base, "index"))
    yield from (index + suffix for suffix in _SCRIPT_SUFFIXES)
    if base.endswith(".js"):  # TypeScript names the file it compiles to
        yield from (base[:-len(".js")] + suffix for suffix in (".ts", ".tsx"))


def resolve(path: str, spec: str, tree: Container[str]) -> str:
    """The file of `tree` that `path` imports as `spec`; "" for an outside package or itself."""
    candidates = (_python_candidates if path.endswith(".py") else _script_candidates)(path, spec)
    target = next((candidate for candidate in candidates if candidate in tree), "")
    return "" if target == path else target


def _layer(path: str, policy: Policy) -> Optional[int]:
    return next((at for at, layer in enumerate(policy.layers) if _matches(path, layer.paths)), None)


def _atom(path: str, policy: Policy) -> Optional[int]:
    """The atomic level of a file under the atomic folder, -1 when misplaced there; None elsewhere."""
    if not policy.atomic or not path.startswith(policy.atomic + "/") or is_test_path(path):
        return None
    part = path[len(policy.atomic) + 1:].split("/")[0]
    return _ATOMS.index(part) if part in _ATOMS else -1


def _forbidden(path: str, spec: str, names: Iterable[str]) -> bool:
    mark = "." if path.endswith(".py") else "/"
    spec = spec[len("node:"):] if spec.startswith("node:") else spec
    return any(spec == name or spec.startswith(name + mark) for name in names)


def _goes_up(path: str, spec: str, target: str, policy: Policy) -> bool:
    here = _layer(path, policy)
    if here is not None:
        above = _layer(target, policy) if target else None
        if above is not None and above < here:
            return True
        if not target and _forbidden(path, spec, policy.layers[here].forbid):
            return True
    level, other = _atom(path, policy), _atom(target, policy) if target else None
    return level is not None and other is not None and 0 <= level < other


def layer_spots(path: str, imports: Iterable[Spot], tree: Container[str], policy: Policy) -> Iterator[Spot]:
    """A file misplaced under the atomic folder, and each import a layer or level does not allow."""
    if _atom(path, policy) == -1:
        yield Spot(1, "folder")
    for spot in imports:
        target = resolve(path, spot.subject, tree)
        if _goes_up(path, spot.subject, target, policy):
            yield Spot(spot.line, target or spot.subject)
