"""Zero-token tests for proof_report.py and proof_run.report: real unittest runs, vitest as the JSON it saves."""
from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import contractor_box as cb
import proof_report as pr
import proof_run
from handoff import git
from verify_run import run_command

UNITTEST = shlex.join([sys.executable, "-B", "-m", "unittest", "test_x"])
VITEST = "npx vitest run"
TIMEOUT_S = 60
STUB = """
def parse(text):
    raise NotImplementedError


def total(rows):
    return None
"""
SPY = "Error: vi.spyOn() can only spy on a function. Received undefined."


def _run(source: str, stub: str = STUB, proof: str = UNITTEST) -> pr.Report:
    with tempfile.TemporaryDirectory(prefix="factory-proof-") as tmp:
        Path(tmp, "usage.py").write_text(stub, encoding="utf-8")
        Path(tmp, "test_x.py").write_text(textwrap.dedent(source), encoding="utf-8")
        code, output = run_command(Path(tmp), proof, TIMEOUT_S)
    return pr.read(proof, code, output, None)


def _case(body: str) -> pr.Report:
    """A report of a module with one test class; `body` holds its methods."""
    head = "import unittest\nimport usage\n\n\nclass T(unittest.TestCase):\n"
    return _run(head + textwrap.indent(textwrap.dedent(body), "    "))


def _result(status: str, message: str = "", name: str = "usage parses") -> dict:
    """One entry of `assertionResults`, as vitest 5.1.2 writes it."""
    return {"ancestorTitles": [], "fullName": name, "status": status, "title": name,
            "failureMessages": [message] if message else [], "meta": {}, "tags": [], "benchmarks": []}


def _file(*results: dict, message: str = "", name: str = "a.test.ts", status: str = "failed") -> dict:
    """One entry of `testResults`."""
    return {"assertionResults": list(results), "startTime": 1, "endTime": 2, "status": status, "message": message,
            "name": f"/p/web/src/{name}"}


def _saved(*files: dict) -> pr.Report:
    statuses = [result["status"] for file in files for result in file["assertionResults"]]
    saved = {"numTotalTests": len(statuses), "numPassedTests": statuses.count("passed"),
             "numFailedTests": statuses.count("failed"), "numPendingTests": statuses.count("skipped"),
             "numTodoTests": statuses.count("todo"), "success": False, "testResults": list(files)}
    output = "JSON report written to /p/web/.factory-proof-report.json\n"
    return pr.read(VITEST, 1, output, json.dumps(saved).encode("utf-8"))


def _vitest(*results: dict) -> pr.Report:
    return _saved(_file(*results))


def _thrown(error: str) -> str:
    return f"{error}\n    at /p/web/src/usage.ts:2:9\n    at file:///p/node_modules/vitest/dist/run.js:1:1"


class UnittestTests(unittest.TestCase):
    def test_not_implemented_and_failed_expectations_are_fit(self) -> None:
        report = _case('''
            def test_stub(self):
                usage.parse("a")

            def test_value(self):
                """A docstring."""
                self.assertEqual(usage.total([1]), 1)

            def test_long_message(self):
                self.assertEqual(["a" * 90, "b"], ["a" * 90, "c"])
        ''')
        self.assertEqual((report.ok, report.tests, report.passed, len(report.failures)), (False, 3, 0, 3))
        errors = {f.test.split(" ")[0]: f.error for f in report.failures}
        self.assertEqual(errors["test_stub"], "NotImplementedError")
        self.assertEqual(errors["test_value"], "AssertionError: None != 1")
        self.assertTrue(errors["test_long_message"].startswith("AssertionError: Lists differ"))
        self.assertEqual(pr.unfit(report), [])
        self.assertTrue(report.lines[-1].startswith("FAILED"))

    def test_a_test_that_fails_by_its_own_mistake_is_not_fit(self) -> None:
        report = _case('''
            def test_call(self):
                usage.total(1, 2)

            def test_name(self):
                usage.missing

            def test_chained(self):
                try:
                    usage.parse("a")
                except NotImplementedError:
                    raise KeyError("k")
        ''')
        lines = pr.unfit(report)
        self.assertEqual(len(lines), 3)
        self.assertTrue(any("TypeError: " in line for line in lines))
        self.assertTrue(any("AttributeError: " in line for line in lines))
        self.assertTrue(any(line.endswith("KeyError: 'k'") for line in lines))

    def test_an_exception_of_the_product_is_read_with_its_module(self) -> None:
        stub = "class BadLine(Exception):\n    pass\n"
        report = _run("""
            import unittest, usage
            class T(unittest.TestCase):
                def test_own(self):
                    raise usage.BadLine("line 3")
        """, stub)
        self.assertEqual([f.error for f in report.failures], ["usage.BadLine: line 3"])
        self.assertEqual(len(pr.unfit(report)), 1)

    def test_passing_skipped_and_expected_failures_refuse(self) -> None:
        report = _case('''
            def test_stub(self):
                usage.parse("a")

            def test_passes(self):
                pass

            @unittest.skip("later")
            def test_skipped(self):
                pass

            @unittest.expectedFailure
            def test_expected(self):
                usage.parse("a")
        ''')
        self.assertEqual((report.tests, report.passed), (4, 3))
        self.assertEqual(pr.unfit(report), ["3 of 4 tests passed or were skipped"])
        green = _case("def test_passes(self):\n    pass\n")
        self.assertEqual((green.ok, green.tests, green.passed, green.failures), (True, 1, 1, ()))
        self.assertTrue(pr.unfit(green))

    def test_subtests_count_once_and_the_unfit_one_is_kept(self) -> None:
        report = _case('''
            def test_cases(self):
                for i, call in enumerate((usage.parse, usage.parse, len)):
                    with self.subTest(i=i):
                        call(1)

            def test_more(self):
                with self.subTest("one"):
                    self.fail("no")
                with self.subTest("two"):
                    self.fail("no")
        ''')
        self.assertEqual((report.tests, report.passed, len(report.failures)), (2, 0, 2))
        self.assertEqual(len(pr.unfit(report)), 1)
        self.assertIn("TypeError", pr.unfit(report)[0])

    def test_a_module_that_does_not_load_is_refused(self) -> None:
        discover = shlex.join([sys.executable, "-B", "-m", "unittest", "discover"])
        at_import = "import usage\nusage.parse('at import')\n"
        for source, proof in (("import missing_module\n", UNITTEST), (at_import, discover)):
            with self.subTest(source=source):
                report = _run(source, proof=proof)
                self.assertEqual((report.tests, report.passed, len(report.failures)), (1, 0, 1))
                self.assertTrue(report.failures[0].test.endswith(pr.NOT_RUN))
                self.assertEqual(len(pr.unfit(report)), 1)
        named = _run(at_import)  # named directly, only an ImportError is turned into a test
        self.assertEqual((named.tests, named.failures),
                         (0, (pr.Failure(pr.THE_MODULE + pr.NOT_RUN, "NotImplementedError"),)))
        self.assertEqual(pr.unfit(named)[:2], [
            "no test ran", f"the test module (did not run): NotImplementedError; {pr.SET_UP_ADVICE}"])

    def test_a_class_setup_that_fails_leaves_the_others_counted(self) -> None:
        report = _run("""
            import unittest, usage
            class A(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    usage.parse("a")
                def test_never(self):
                    pass
            class B(unittest.TestCase):
                def test_passes(self):
                    pass
        """)
        self.assertEqual((report.tests, report.passed), (1, 1))
        self.assertTrue(report.failures[0].test.startswith("setUpClass"))
        self.assertEqual(len(pr.unfit(report)), 2)

    def test_a_stub_in_a_tear_down_is_accepted_after_the_tests_failed(self) -> None:
        for where in ("def tearDownModule():\n    usage.parse(1)\n",
                      "class T(T):\n    @classmethod\n    def tearDownClass(cls):\n        usage.parse(1)\n",
                      "class T(T):\n    @classmethod\n    def setUpClass(cls):\n"
                      "        cls.addClassCleanup(usage.parse, 1)\n"):
            with self.subTest(where=where):
                report = _run("import unittest, usage\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                              "        usage.parse(1)\n" + where)
                self.assertEqual(report.passed, 0)
                self.assertTrue(any(f.test.startswith("tearDown") for f in report.failures))
                self.assertEqual(pr.unfit(report), [])

    def test_a_tear_down_hides_no_passing_test_and_no_mistake(self) -> None:
        report = _run("""
            import unittest, usage
            class T(unittest.TestCase):
                @classmethod
                def tearDownClass(cls):
                    usage.total()
                def test_passes(self):
                    pass
        """)
        self.assertEqual((report.tests, report.passed), (1, 1))
        lines = pr.unfit(report)
        self.assertEqual(lines[0], "1 of 1 tests passed or were skipped")
        self.assertIn("TypeError", lines[1])
        self.assertNotIn(pr.SET_UP_ADVICE, "\n".join(lines))

    def test_a_set_up_that_ran_too_early_says_what_to_change(self) -> None:
        head = "import unittest, usage\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"
        in_class = head + "    @classmethod\n    def setUpClass(cls):\n        usage.parse(1)\n"
        for source in (in_class, head + "def setUpModule():\n    usage.parse(1)\n", head + "usage.parse(1)\n"):
            with self.subTest(source=source):
                told = [line for line in pr.unfit(_run(source)) if line.endswith("; " + pr.SET_UP_ADVICE)]
                self.assertEqual(len(told), 1)
                self.assertIn("NotImplementedError", told[0])
        self.assertNotIn(pr.SET_UP_ADVICE, "\n".join(pr.unfit(_run("import missing_module\n"))))

    def test_the_exception_is_never_cut_from_the_lines(self) -> None:
        report = _run("import unittest\nX = undefined_helper_name\n")
        lines = pr.unfit(report)
        self.assertLessEqual(len(lines), pr.MAX_UNFIT_LINES)
        self.assertEqual(lines[1], "the test module (did not run): NameError: name 'undefined_helper_name' is not defined")
        self.assertEqual(lines[-1], report.lines[-1])
        self.assertIn("NameError", lines[-1])
        long = _run("raise ValueError('first' + ' more\\n' * 40)\n")
        self.assertNotIn("ValueError", "\n".join(long.lines))  # the end of the output no longer holds it
        self.assertIn("the test module (did not run): ValueError: first more", pr.unfit(long))

    def test_without_a_readable_failure_the_exception_stays(self) -> None:
        early = "\x1b[31mError: Cannot find module\x1b[0m\n" + "".join(f"    at frame {i}\n" for i in range(14))
        late = "".join(f"line {i}\n" for i in range(30)) + "Error: Cannot find module\n"
        saved = b'{"numTotalTests": 1, "numFailedTests": 1, "testResults": []}'
        for output, data, first in ((early, None, "no test ran"), (late, None, "no test ran"),
                                    (early, saved, "no failing test could be read"),
                                    (late, saved, "no failing test could be read")):
            with self.subTest(first=first, output=output[:12]):
                lines = pr.unfit(pr.read(VITEST, 1, output, data))
                self.assertEqual((lines[0], len(lines)), (first, pr.MAX_UNFIT_LINES))
                self.assertIn("Error: Cannot find module", lines[1])
                self.assertEqual(lines[-1], output.splitlines()[-1])

    def test_what_a_buffered_test_printed_is_not_its_error(self) -> None:
        proof = shlex.join([sys.executable, "-B", "-m", "unittest", "-b", "test_x"])
        report = _run("""
            import sys, unittest, usage
            class T(unittest.TestCase):
                def test_out(self):
                    print("TypeError: printed")
                    usage.parse(1)
                def test_err(self):
                    print("KeyError: printed", file=sys.stderr)
                    usage.parse(1)
        """, proof=proof)
        self.assertEqual([f.error for f in report.failures], ["NotImplementedError"] * 2)
        self.assertEqual(pr.unfit(report), [])

    def test_colour_and_the_older_heading(self) -> None:
        output = ("F\n" + "=" * 70 + "\nFAIL: test_a (test_x.T) (i=1)\n" + "-" * 70 + "\nTraceback (most recent "
                  "call last):\n  File \"x\", line 1\n\x1b[1;35mAssertionError\x1b[0m: \x1b[35ma\x07b\x1b[0m\n\n"
                  + "-" * 70 + "\nRan 1 test in 0.001s\n\nFAILED (failures=1)\n")
        report = pr.read(UNITTEST, 1, output, None)
        self.assertEqual(report.failures, (pr.Failure("test_a (test_x.T)", "AssertionError: ab"),))

    def test_a_run_that_timed_out_or_printed_nothing(self) -> None:
        late = pr.read(UNITTEST, None, "suite timed out after 1 s", None)
        self.assertEqual((late.ok, late.tests, late.failures, late.lines), (False, 0, (), ("suite timed out after 1 s",)))
        self.assertEqual(pr.unfit(late), ["no test ran", "suite timed out after 1 s"])
        self.assertEqual(pr.read(UNITTEST, 3, "", None).lines, ("suite exited 3",))
        self.assertEqual(len(pr.read("make", 1, "x\n" * 40, None).lines), pr.MAX_TAIL_LINES)


class VitestTests(unittest.TestCase):
    def test_failed_expectations_and_not_implemented_stubs_are_fit(self) -> None:
        report = _vitest(*[_result("failed", _thrown(error), f"t{i}") for i, error in enumerate((
            "AssertionError: expected 1 to be 2 // Object.is equality", "Error: Not implemented",
            "NotImplementedError: parse", "TestingLibraryElementError: Unable to find an element with the text: a."))])
        self.assertEqual((report.tests, report.passed, len(report.failures)), (4, 0, 4))
        self.assertEqual(report.failures[0].error, "AssertionError: expected 1 to be 2 // Object.is equality")
        self.assertEqual(pr.unfit(report), [])

    def test_other_errors_and_tests_that_did_not_fail_are_not_fit(self) -> None:
        for error in (SPY, 'Error: The property "gone" is not defined on the object.', "TypeError: x is not a function",
                      ""):
            with self.subTest(error=error):
                self.assertEqual(len(pr.unfit(_vitest(_result("failed", _thrown(error))))), 1)
        for status in ("passed", "todo"):
            with self.subTest(status=status):
                report = _vitest(_result(status), _result("failed", "AssertionError: a"))
                self.assertEqual(report.passed, 1)
                self.assertEqual(pr.unfit(report), ["1 of 2 tests passed or were skipped"])
        green = _saved(_file(_result("skipped"), status="passed"))
        self.assertEqual(pr.unfit(green), ["1 of 1 tests passed or were skipped"])

    def test_a_stub_in_before_each_fails_each_test_as_it_must(self) -> None:
        report = _vitest(*[_result("failed", _thrown("Error: Not implemented"), name) for name in ("one", "two")])
        self.assertEqual((report.tests, report.passed, pr.unfit(report)), (2, 0, []))

    def test_a_before_all_that_throws_says_what_to_change(self) -> None:
        told = f"a.test.ts (did not run): {pr.SKIPPED_BY_HOOK}; {pr.SET_UP_ADVICE}"
        alone = _vitest(_result("skipped", name="one"), _result("skipped", name="two"))
        self.assertEqual(pr.unfit(alone), ["2 of 2 tests passed or were skipped", told])
        beside = _vitest(_result("skipped"), _result("failed", "AssertionError: a"))  # or an it.skip: the same JSON
        self.assertEqual(pr.unfit(beside), ["1 of 2 tests passed or were skipped", told])
        spoken = _saved(_file(_result("skipped"), message="Error: Not implemented"))
        self.assertEqual(pr.unfit(spoken)[1], f"a.test.ts (did not run): Error: Not implemented; {pr.SET_UP_ADVICE}")

    def test_a_file_that_does_not_load_is_refused(self) -> None:
        at_module = _file(message="Not implemented", name="b.test.ts")
        alone = _saved(at_module)
        self.assertEqual(alone.tests, 0)
        self.assertEqual(alone.failures, (pr.Failure("b.test.ts" + pr.NOT_RUN, "Not implemented"),))
        self.assertEqual(pr.unfit(alone)[:2],
                         ["no test ran", f"b.test.ts (did not run): Not implemented; {pr.SET_UP_ADVICE}"])
        beside = _saved(_file(_result("failed", "AssertionError: a")), at_module)
        self.assertEqual(len(pr.unfit(beside)), 1)
        syntax = _file(message="Transform failed with 1 error:\n\n[PARSE_ERROR] Unexpected token\n", name="f.test.ts")
        self.assertEqual(pr.unfit(_saved(syntax))[1], "f.test.ts (did not run): Transform failed with 1 error:")
        silent = _saved(_file())
        self.assertEqual(pr.unfit(silent)[1], "a.test.ts (did not run): no error could be read")

    def test_no_readable_file_is_no_test(self) -> None:
        for saved in (None, b"", b"not json", b"[]", b'{"numTotalTests": 1}', b'{"numTotalTests": Infinity, '
                      b'"numFailedTests": 0, "testResults": []}', b'{"numTotalTests": 1, "numFailedTests": 1, '
                      b'"testResults": [1]}', b"[" * 100_000):
            with self.subTest(saved=saved and saved[:30]):
                report = pr.read(VITEST, 1, "boom\n", saved)
                self.assertEqual((report.tests, report.passed, report.failures, report.lines), (0, 0, (), ("boom",)))
                self.assertEqual(pr.unfit(report), ["no test ran", "boom"])

    def test_names_and_errors_are_cleaned_and_cut(self) -> None:
        report = _vitest(_result("failed", "\x1b[31mAssertionError\x1b[39m:\t" + "x" * 400, "a\x00\ud800b"))
        self.assertEqual(report.failures[0].test, "ab")
        self.assertEqual(len(report.failures[0].error), pr.MAX_ERROR_CHARS)
        self.assertTrue(report.failures[0].error.startswith("AssertionError: xx"))
        many = _vitest(*[_result("failed", SPY, f"t{i}") for i in range(40)])
        self.assertEqual(len(pr.unfit(many)), pr.MAX_UNFIT_LINES)


class CommandTests(unittest.TestCase):
    def test_runner_and_the_report_option(self) -> None:
        self.assertEqual(pr.runner("python3 -I -m unittest discover -s tests"), "unittest")
        for proof in ("npx vitest run", "node_modules/.bin/vitest run --root web"):
            self.assertEqual(pr.runner(proof), "vitest")
        for proof in ("python3 -c 'import unittest'", "python3 -m pytest", "npm test", "unittest", "echo '"):
            self.assertEqual(pr.runner(proof), "")
        self.assertEqual(pr.with_report(UNITTEST, "/t/r.json"), UNITTEST)
        self.assertEqual(shlex.split(pr.with_report(VITEST, "/a b/r.json")),
                         ["npx", "vitest", "run", "--reporter=json", "--outputFile=/a b/r.json"])

    def test_named_by_path_and_by_module(self) -> None:
        paths = ["web/src/__tests__/x.test.tsx", "tests/a.py", "tests/b.py", "other.py"]
        self.assertEqual(pr.named("vitest run --root web src/__tests__/x.test.tsx", paths), [paths[0]])
        self.assertEqual(pr.named("python3 -m unittest tests.a.Class", paths), ["tests/a.py"])
        self.assertEqual(pr.named("python3 -m unittest tests.a.Class.test_one tests.b", paths), paths[1:3])
        self.assertEqual(pr.named("python3 -m unittest ./tests/b.py::T::test", paths), ["tests/b.py"])
        self.assertEqual(pr.named("python3 -m unittest discover -s tests -p a.py", iter(paths)), ["tests/a.py"])
        self.assertEqual(pr.named("python3 -m unittest tests.c 'x", paths), [])


class RunTests(unittest.TestCase):
    """proof_run.report without the lock, which test_contractor_box.py covers."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="factory-proof-")
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name))
        self.repo, self.scenarios = root / "prod", root / "prod.scenarios"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@example.invalid")
        self.box = cb.box_for(self.repo)
        lock = mock.patch.object(cb, "proof_lock", return_value=[])
        lock.start()
        self.addCleanup(lock.stop)

    def commit(self, **files: str) -> None:
        for name, text in files.items():
            (self.repo / name.replace("__", ".")).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A", "-f")
        git(self.repo, "commit", "-q", "-m", "start")

    def report(self, proof: str, changes: dict) -> pr.Report:
        return proof_run.report(self.box, self.repo, self.scenarios, changes, proof, TIMEOUT_S)

    def test_unittest_on_a_new_export_with_the_changes(self) -> None:
        self.commit(usage__py=STUB)
        test = b"import unittest, usage\nclass T(unittest.TestCase):\n def test_a(self):\n  usage.parse(1)\n"
        report = self.report(UNITTEST, {"test_x.py": (test, False)})
        self.assertEqual((report.tests, [f.error for f in report.failures]), (1, ["NotImplementedError"]))
        self.assertFalse((self.repo / "test_x.py").exists())

    def test_vitest_saves_its_report_where_only_this_run_writes_it(self) -> None:
        stand_in = ("import json, sys\n"
                    "out = sys.argv[-1].partition('--outputFile=')[2]\n"
                    "if 'silent' not in sys.argv:\n"
                    "    json.dump({'numTotalTests': 2, 'numFailedTests': 0, 'testResults': []}, open(out, 'w'))\n")
        old = json.dumps({"numTotalTests": 9, "numFailedTests": 0, "testResults": []})
        self.commit(vitest=stand_in, **{"__factory-proof-report__json": old})
        proof = shlex.join([sys.executable, "vitest"])
        report = self.report(proof, {})
        self.assertEqual((report.ok, report.tests, report.passed), (True, 2, 2))
        self.assertEqual(self.report(proof + " silent", {}).tests, 0)


if __name__ == "__main__":
    unittest.main()
