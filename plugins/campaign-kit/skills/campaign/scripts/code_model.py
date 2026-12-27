"""What the readers of code_facts share: the facts they return, what a test file is, and the patterns and
judgements that do not depend on the language. Imports no kit file. Standard library only, Python 3.9+."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, List, Mapping, Tuple

CODE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")
TEST_DIRS = frozenset(("tests", "test", "__tests__"))
_TEST_NAME = re.compile(r"^test_.*\.py$|_test\.py$|\.(test|spec)\.(js|mjs|cjs|ts|tsx|jsx)$|^(test-setup|setuptests)\.")
SILENCER = re.compile(r"(?P<noqa>#\s*noqa\b)|(?P<type_ignore>#\s*type:\s*ignore\b)"
                       r"|(?P<eslint_disable>eslint-disable\b)|(?P<ts_ignore>@ts-(?:ignore|expect-error)\b)")
SECRET = re.compile(r"(?P<aws_key>AKIA[0-9A-Z]{16})|(?P<private_key>-----BEGIN [A-Z ]*PRIVATE KEY)"
                     # a digit, and a capital or 32 hex characters: CSS names such as sk-folding-cube-wrapper are no keys
                     r"|(?P<api_key>\bsk-(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Z]|[a-z0-9-]*[0-9a-f]{32})"
                     r"[A-Za-z0-9_-]{20,})"
                     r"|(?P<github_token>\bgh[pousr]_[A-Za-z0-9]{30,})"
                     r"|(?P<google_key>\bAIza[0-9A-Za-z_-]{30,})")
_URL = re.compile(r"https?://(?:[^/\s\"'`@]*@)?([\w.-]+)")  # what precedes an @ may be a token: never reported
_LOCAL_HOSTS = frozenset(("localhost", "127.0.0.1", "www.w3.org"))
_SMALL, _NOT_A_STATUS = 10, 300   # whole numbers under the first are never magic; the second is no HTTP status
_HTTP = range(200, 512)
_UNITS = frozenset((24, 60, 1000, 1024, 3600, 86400, 86400000, 1000000000))


@dataclass(frozen=True)
class Function:
    name: str        # nested names joined: "Store.save", "App.onKeyDown", "App.<arrow>"
    line: int
    lines: int       # first to last line, nested functions included
    complexity: int
    params: int      # self/cls, *args, **kwargs not counted; a destructured object is 1
    kind: str        # "function" | "ui" | "test" | "suite"


@dataclass(frozen=True)
class Spot:
    line: int
    subject: str     # no whitespace; never the secret itself


@dataclass(frozen=True)
class Facts:
    lines: int
    functions: Tuple[Function, ...] = ()
    imports: Tuple[Spot, ...] = ()       # subject = the module as written: "bridge.x.Y", ".a", "@/lib/api"
    spots: Mapping[str, Tuple[Spot, ...]] = field(default_factory=dict)  # rule name -> spots; empty rules left out
    unreadable: str = ""                 # why; then functions, imports and spots are empty


def is_test_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    name = parts[-1].lower()
    in_tests = name.endswith(CODE_SUFFIXES) and any(part.lower() in TEST_DIRS for part in parts[:-1])
    return in_tests or bool(_TEST_NAME.search(name))


def function_kind(path: str, name: str, suite: bool) -> str:
    if is_test_path(path):
        return "suite" if suite else "test"
    component = path.endswith((".tsx", ".jsx")) and name[:1].isupper()
    return "ui" if not path.endswith(".py") and (component or re.match(r"use[A-Z]", name)) else "function"


def line_matches(pattern: re.Pattern, text: str, first: int = 1) -> Iterator[Tuple[int, re.Match]]:
    """Each match of `pattern` with its line, `text` starting on line `first`."""
    for found in pattern.finditer(text):
        yield first + text.count("\n", 0, found.start()), found


def label(found: re.Match) -> str:
    return found.lastgroup.replace("_", "-")


def url_spots(line: int, text: str) -> Iterator[Spot]:
    hosts = ((at, found.group(1).rstrip(".")) for at, found in line_matches(_URL, text, line))
    return (Spot(at, host) for at, host in hosts if host and host not in _LOCAL_HOSTS)


def is_magic(value: float, literal: str) -> bool:
    whole = isinstance(value, int) or value.is_integer()
    status = value in _HTTP and value != _NOT_A_STATUS
    return literal[:2].lower() not in ("0o", "0x") and not (whole and (value < _SMALL or status or value in _UNITS))


def constant_spot(line: int, name: str, value: object) -> List[Spot]:
    """`NAME=literal` for a text or number; nothing when the literal is a secret."""
    if type(value) not in (str, int, float) or SECRET.search(str(value)):
        return []
    return [Spot(line, f"{name}=" + repr(value).replace(" ", "\\x20"))]
