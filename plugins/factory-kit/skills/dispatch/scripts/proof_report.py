"""Read what a proof printed: which tests ran, which failed and with what, and whether that is how tests of missing
code fail.

Pure: no git, no disk, no kit import. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Set, Tuple

UNITTEST, VITEST = "unittest", "vitest"
MAX_ERROR_CHARS = 200
MAX_TAIL_CHARS = 200
MAX_TAIL_LINES = 15
MAX_UNFIT_LINES = 15
NOT_RUN = " (did not run)"  # after the name of a module, file or fixture that failed before its tests could run
FIT_STARTS = ("AssertionError", "NotImplementedError", "TestingLibraryElementError")
FIT_WORDS = "not implemented"
SET_UP_ADVICE = "call the code under test in the test itself or in setUp / beforeEach"
SKIPPED_BY_HOOK = "tests were skipped and vitest gives no error, as when a beforeAll throws"
THE_MODULE = "the test module"  # one that raised before unittest made a test of it

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
# Tab and newline stay. A lone surrogate, which JSON may hold, could not be written out again.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
_HEADING = re.compile(r"^={70}\n(?:ERROR|FAIL): (.+)$", re.M)
_BLOCK_END = re.compile(r"^(?:={70}|-{70}\nRan \d+ tests? in .*)$", re.M)
_RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
_TEST_NAME = re.compile(r"\S+ \([^)]*\)")  # what follows it names a subtest
_SET_UP = re.compile(r"setUp(?:Class|Module) \(")  # cleanups are reported under the tearDown names
_TEAR_DOWN = re.compile(r"tearDown(?:Class|Module) \(")
_BUFFERED = re.compile(r"^(?:Stdout|Stderr):$", re.M)  # with -b: what the test printed follows the traceback
# A builtin ends in one of these words; any other exception is printed with its module before a capitalised name.
_EXCEPTION = re.compile(
    r"^(?:(?:\w+\.)*\w*(?:Error|Exception|Warning|Exit|Interrupt|Iteration)|(?:\w+\.)+[A-Z]\w*)(?::.*)?$", re.M)


@dataclass(frozen=True)
class Failure:
    test: str
    error: str  # first line of the error, colour and control characters out


@dataclass(frozen=True)
class Report:
    ok: bool  # exit code 0
    tests: int  # how many ran
    passed: int  # tests that did not fail: skipped, pending and todo ones count here
    failures: Tuple[Failure, ...]
    lines: Tuple[str, ...]  # last non-blank lines, as run_suite gives them


def _words(proof: str) -> List[str]:
    try:
        return shlex.split(proof)
    except ValueError:
        return []


def runner(proof: str) -> str:
    """"unittest", "vitest", or "" for a command whose output is not read."""
    words = _words(proof)
    if ("-m", UNITTEST) in zip(words, words[1:]):
        return UNITTEST
    return VITEST if any(os.path.basename(word) == VITEST for word in words) else ""


def with_report(proof: str, target: str) -> str:
    """The command that also saves what `read` needs in `target`."""
    if runner(proof) != VITEST:
        return proof
    return f"{proof} --reporter=json {shlex.quote('--outputFile=' + target)}"


def _plain(text: str) -> str:
    return _CONTROL.sub("", _ANSI.sub("", text))


def _first_line(text: object) -> str:
    lines = _plain(str(text or "")).replace("\t", " ").splitlines()
    return next((line.strip() for line in lines if line.strip()), "")[:MAX_ERROR_CHARS]


def _fit(error: str) -> bool:
    return error.startswith(FIT_STARTS) or FIT_WORDS in error.lower()


# ---- unittest ------------------------------------------------------------------------------------


def _blocks(text: str) -> Iterable[Tuple[str, str]]:
    """(heading, block) of each ERROR: and FAIL: of a run."""
    for found in _HEADING.finditer(text):
        end = _BLOCK_END.search(text, found.end())
        block = text[found.end():end.start() if end else len(text)]
        yield found.group(1), _BUFFERED.split(block)[0]


def _exception(block: str) -> str:
    lines = [found.group(0) for found in _EXCEPTION.finditer(block)]
    return _first_line(lines[-1]) if lines else ""


def _named_test(heading: str) -> Tuple[str, str, bool]:
    """(the test without its subtest, its name for the report, whether `Ran N tests` counts it)"""
    found = _TEST_NAME.match(heading)
    test = found.group(0) if found else heading
    set_up = bool(_SET_UP.match(test))
    mark = NOT_RUN if set_up or "unittest.loader._FailedTest" in test else ""
    return test, _first_line(test) + mark, not (set_up or _TEAR_DOWN.match(test))


def _raised_at_import(text: str) -> dict:
    """A module named directly that raised at import: unittest prints a bare traceback and makes no test of it."""
    error = _exception(text)
    return {THE_MODULE + NOT_RUN: error} if error else {}


def _unittest(output: str) -> Tuple[int, int, List[Failure]]:
    text = _plain(output)
    errors: dict = {}
    counted: Set[str] = set()
    for heading, block in _blocks(text):
        test, name, is_test = _named_test(heading)
        if is_test:
            counted.add(test)
        error = _exception(block)
        # One entry per test. Of several subtests the one that did not fail as it must is kept.
        if name not in errors or (_fit(errors[name]) and not _fit(error)):
            errors[name] = error
    ran_lines = _RAN.findall(text)
    tests = int(ran_lines[-1]) if ran_lines else 0
    if not ran_lines and not errors:
        errors = _raised_at_import(text)
    return tests, max(0, tests - len(counted)), [Failure(name, error) for name, error in errors.items()]


# ---- vitest --------------------------------------------------------------------------------------


def _not_run(file: dict, results: list) -> List[Failure]:
    """A failed file without results did not load. One with skipped tests may be a beforeAll that threw: vitest 5 marks
    its tests skipped and leaves the message empty."""
    skipped = any(result.get("status") == "skipped" for result in results)
    if file.get("status") != "failed" or (results and not skipped):
        return []
    name = _first_line(os.path.basename(str(file.get("name", "")))) + NOT_RUN
    return [Failure(name, _first_line(file.get("message")) or (SKIPPED_BY_HOOK if skipped else ""))]


def _file_failures(file: dict) -> List[Failure]:
    results = file.get("assertionResults") or []
    return _not_run(file, results) + [
        Failure(_first_line(result.get("fullName")), _first_line((result.get("failureMessages") or [""])[0]))
        for result in results if result.get("status") == "failed"]


def _vitest(saved: Optional[bytes]) -> Tuple[int, int, List[Failure]]:
    """The saved JSON was written by a run of a worker's code: anything in it that is not as expected reads as nothing."""
    try:
        data = json.loads(saved or b"")
        total, failed = int(data["numTotalTests"]), int(data["numFailedTests"])
        failures = [failure for file in data["testResults"] for failure in _file_failures(file)]
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return 0, 0, []
    return total, max(0, total - failed), failures


# ---- The report ----------------------------------------------------------------------------------


def _tail(code: Optional[int], output: str) -> Tuple[str, ...]:
    tail = [line.rstrip()[:MAX_TAIL_CHARS] for line in output.splitlines() if line.strip()][-MAX_TAIL_LINES:]
    if not tail and code:
        tail = [f"suite exited {code}"]
    return tuple(tail)


def read(proof: str, code: Optional[int], output: str, saved: Optional[bytes]) -> Report:
    """`code` and `output` as verify_run.run_command gives them; `saved` is the file named to `with_report`."""
    kind = runner(proof)
    tests, passed, failures = 0, 0, []
    if kind == UNITTEST:
        tests, passed, failures = _unittest(output)
    elif kind == VITEST:
        tests, passed, failures = _vitest(saved)
    return Report(code == 0, tests, passed, tuple(failures), _tail(code, output))


def _refusal(failure: Failure) -> str:
    """One line. Where a set-up outside the tests ran too early, it also says what to change."""
    line = f"{failure.test}: {failure.error or 'no error could be read'}"
    early = failure.test.endswith(NOT_RUN) and (
        _fit(failure.error) or bool(_SET_UP.match(failure.test)) or failure.error == SKIPPED_BY_HOOK)
    return f"{line}; {SET_UP_ADVICE}" if early else line


def _with_tail(head: List[str], lines: Sequence[str]) -> List[str]:
    """`head`, then as much of the end of what was printed as fits. An exception printed there is never left out."""
    head = head[:MAX_UNFIT_LINES - 1]
    error = _exception(_plain("\n".join(lines)))
    if error and not any(error in line for line in head):
        head.append(error)
    room = MAX_UNFIT_LINES - len(head)
    return [*head, *lines[max(0, len(lines) - room):]] if room else head


def unfit(report: Report) -> List[str]:
    """Why these are not the failures of tests of missing code; [] when every test ran and failed as it must."""
    wrong = [_refusal(failure) for failure in report.failures
             if failure.test.endswith(NOT_RUN) or not _fit(failure.error)]
    if report.passed:
        wrong.insert(0, f"{report.passed} of {report.tests} tests passed or were skipped")
    if not report.tests:
        return _with_tail(["no test ran", *wrong], report.lines)
    if not report.passed and not report.failures:
        return _with_tail(["no failing test could be read"], report.lines)
    return wrong[:MAX_UNFIT_LINES]


# ---- What a proof names --------------------------------------------------------------------------


def _by_path(word: str, paths: Sequence[str]) -> List[str]:
    word = word[2:] if word.startswith("./") else word
    return [path for path in paths if path == word or path.endswith("/" + word)]


def _by_module(word: str, paths: Sequence[str]) -> List[str]:
    """`a.b.c.Class` names a/b/c.py: the longest prefix that is one of `paths`."""
    parts = word.split(".")
    if len(parts) < 2 or not all(part.isidentifier() for part in parts):
        return []
    modules = ("/".join(parts[:length]) + ".py" for length in range(len(parts), 0, -1))
    return next(([module] for module in modules if module in paths), [])


def named(proof: str, paths: Iterable[str]) -> List[str]:
    """Those of `paths` that the proof names, by path or as a Python module."""
    paths = list(paths)
    found: Set[str] = set()
    for word in _words(proof):
        word = word.split("::")[0]
        found.update(_by_path(word, paths) or _by_module(word, paths))
    return [path for path in paths if path in found]
