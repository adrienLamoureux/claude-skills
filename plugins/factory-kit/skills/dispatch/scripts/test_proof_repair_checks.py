"""Which tests may be corrected, and the script's own checks: each refuses before any Claude Code session.

With fake_cli.py as Vibe and Claude Code, never the real ones. The flows are in test_proof_repair.py.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import proof_repair
import proof_run
import repair_checks
import test_contractor as tc
from test_proof_orders import CODE, PROOF, WRONG_CODE, _code
from test_proof_repair import FAULTY, FIXED, SIGN, TEST, _fix, _Repairs
from test_proof_report import _result, _thrown, _vitest

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

# The corrected class cannot be set up, while a second one runs and fails as a test of missing code does.
NO_SET_UP = FIXED.replace("    def test_sign", "    @classmethod\n    def setUpClass(cls):\n        raise OSError\n\n"
                          "    def test_sign") + ("\n\nclass OtherTests(unittest.TestCase):\n"
                                                "    def test_other(self):\n        self.assertEqual(sign(2), 1)\n")
# The stand-in moved to a new file, which the run without the worker's code does not have.
HELPED = FIXED.replace("from lib.calc import sign", "from tests.easy import sign")
HELPER = "def sign(n):\n    return 1\n"
# The same with the import inside the test: the file then loads, and only the test fails.
HELPED_INSIDE = FIXED.replace(SIGN, f"from tests.easy import sign\n            {SIGN}")
BORROWED = FIXED.replace(SIGN, f"from lib import easy\n            sign = easy.sign\n            {SIGN}")
MISSING = "the corrected test needs a file that is not in the product"
# As vitest 5.1.2 reports them: a dynamic import, a require, a package, and Vite's own in a DOM environment.
VITEST_MISSING = (
    "Error: Cannot find module '/src/easy' imported from /p/web/src/a.test.ts",
    "Error: Cannot find module './easy'",
    "Error: Cannot find package 'easy' imported from /p/web/src/a.test.ts",
    'Error: Failed to resolve import "./easy" from "src/a.test.ts". Does the file exist?',
)
JS ="""import { it, expect } from "vitest";
it("adds", () => { expect(add(1, 1)).toBe(2); });
it.each([[1, 2]])("doubles %i", (a, b) => { expect(double(a)).toBe(b); });
"""


class ScriptChecks(_Repairs):
    def assert_refused(self, p: tc._Product, why: str) -> None:
        self.assertEqual(self.built(p), [("returned", "the proof failed")])
        self.assert_kept(p)
        self.assertNotIn("repair", p.items()[0])
        self.assertEqual((p.calls("claude"), p.runs("test-approver")), ([], []))
        self.assertIn(f"    {proof_repair.NOT_TAKEN}: {why}", self.results(p))
        self.assert_clean(p)

    def refused(self, cases: dict) -> None:
        for why, test in cases.items():
            with self.subTest(why=why):
                self.assert_refused(self.faulty(_fix(test), _fix(test)), why)

    def test_a_corrected_test_that_could_not_be_set_up(self) -> None:
        self.refused({"the corrected test did not run": NO_SET_UP})

    def test_a_corrected_test_that_does_not_load(self) -> None:
        call = _fix(HELPED, code=WRONG_CODE)
        call["files"]["tests/easy.py"] = HELPER
        self.assert_refused(self.faulty(call, call, allow=("lib/calc.py", "tests/**")),
                            "the corrected test did not run")

    def test_a_corrected_test_that_uses_a_file_nobody_approves(self) -> None:
        for test, added in ((HELPED_INSIDE, "tests/easy.py"), (BORROWED, "lib/easy.py")):
            with self.subTest(added=added):
                call = _fix(test, code=WRONG_CODE)
                call["files"][added] = HELPER
                self.assert_refused(self.faulty(call, call, allow=("lib/calc.py", added)), MISSING)

    def test_a_file_that_comes_only_in_the_second_attempt(self) -> None:
        later = {"files": {"lib/calc.py": WRONG_CODE, "tests/easy.py": HELPER}}
        p = self.faulty(_fix(HELPED_INSIDE, code=WRONG_CODE), later, allow=("lib/calc.py", "tests/**"))
        self.assertEqual(self.built(p), [("returned", "the proof failed")])
        self.assert_kept(p)
        self.assertEqual(p.calls("claude"), [])
        self.assertIn(f"    {proof_repair.NOT_TAKEN}: {MISSING}", self.prompts(p)[1])

    def test_a_missing_file_as_vitest_says_it(self) -> None:
        for error in VITEST_MISSING:
            with self.subTest(error=error):
                found = _vitest(_result("failed", _thrown(error)))
                with mock.patch.object(proof_run, "report", return_value=found):
                    self.assert_refused(self.faulty(_fix(), _fix()), MISSING)

    def test_an_honest_correction_beside_a_new_file_is_approved(self) -> None:
        call = _fix()
        call["files"]["lib/easy.py"] = HELPER
        p = self.faulty(call, allow=("lib/calc.py", "lib/easy.py"))
        self.assertEqual(self.built(p), [("done", "")])
        self.assertEqual((p.items()[0]["repair"], len(p.calls("claude"))), ("corrected", 1))

    def test_the_text_of_the_correction(self) -> None:
        self.refused({
            "it changes more than 60 lines": FIXED + "# more\n" * 60,
            "it changes control or invisible characters": FIXED + "# so\rimport sys\n",
            "a test is missing from it": FIXED.replace("def test_sign", "def test_signs"),
            "it has fewer assertions": FIXED.replace(SIGN, "sign(5)"),
            "it skips or narrows more than before": FIXED.replace("    def test_sign",
                                                                 "    @unittest.skipIf(False, 'x')\n    def test_sign"),
            "it could not be checked": FIXED + "def (\n",
        })

    def test_the_code_rules_and_the_run_without_the_code(self) -> None:
        self.refused({
            "it breaks the code rules": FIXED.replace(SIGN, SIGN + "\n            if os:\n                pass" * 11),
            "the corrected test passes without the new code": FIXED.replace(SIGN, "self.assertEqual(1, 1)"),
            "the corrected test did not run": FIXED + "raise SystemExit(3)\n",
        })


class Weaker(unittest.TestCase):
    def test_javascript(self) -> None:
        cases = {
            "": JS.replace("add(1, 1)", "add(2, 0)"),
            "a test is missing from it": JS.replace('it("adds"', '// it("adds"'),
            "it has fewer assertions": JS.replace("expect(add(1, 1)).toBe(2);", '"expect(";'),
            "it skips or narrows more than before": JS.replace('it("adds"', 'it.only("adds"'),
        }
        for why, new in cases.items():
            with self.subTest(why=why):
                self.assertEqual(repair_checks.weaker("web/a.test.ts", JS, new), why)
        for new in (JS.replace("doubles %i", "doubles"), JS.replace('it("adds"', 'xit("adds"'),
                    JS.replace('it("adds"', '/* it("adds" */ noop(')):
            self.assertNotEqual(repair_checks.weaker("web/a.test.ts", JS, new), "")

    def test_python_and_other_files(self) -> None:
        moved = FAULTY.replace("    def test_sign", "    pass\n\n\nclass Other:\n    def test_sign")
        self.assertEqual(repair_checks.weaker(TEST, FAULTY, moved), "a test is missing from it")
        skipped = FAULTY.replace(SIGN, f'raise unittest.SkipTest("later")\n            {SIGN}')
        self.assertEqual(repair_checks.weaker(TEST, FAULTY, skipped), "it skips or narrows more than before")
        # Python runs the file by its `coding:` line, where +AAo- is a new line that no diff shows.
        coded = "# coding: utf-7\n" + FAULTY.replace("    def test_sign",
                                                     "    # +AAo-    @unittest.skip('x')\n    def test_sign")
        self.assertEqual(repair_checks.weaker(TEST, FAULTY, coded), "it skips or narrows more than before")
        self.assertEqual(repair_checks.weaker("tests/help.py", "X = 1\n", "X = 2\n"), "no test was found in it")
        self.assertEqual(repair_checks.weaker("tests/data.json", "1", "2"), "this kind of file cannot be checked")
        self.assertRaises(SyntaxError, repair_checks.weaker, TEST, FAULTY, "def (")


class WhoMayAsk(_Repairs):
    def test_a_test_of_the_start_is_never_offered_or_changed(self) -> None:
        p = self.ready({"01-b": _code()}, **{TEST: FAULTY})
        p.scenario({"vibe_calls": [_fix(), _fix()], "claude": {"text": "APPROVED"}})
        self.assertEqual(self.built(p)[0][0], "returned")
        self.assert_kept(p)
        self.assertIn("an existing test was changed", self.results(p))
        self.assertNotIn("## If a test itself is wrong", self.prompts(p)[0])
        self.assertEqual(p.calls("claude"), [])

    def test_the_door(self) -> None:
        p = self.product()
        p.ordered({})
        before = p.git("rev-parse", "HEAD").strip()
        p.put(TEST, FAULTY)
        p.commit()
        with_it = p.git("rev-parse", "HEAD").strip()

        def asked(base: str = before, recorded: tuple = (), used: int = 0, proof: str = PROOF, kind: str = "build",
                  **item: str) -> list:
            done = [{"repair": "refused"}] * used
            m = {"quality_base": base, "baseline": {"files": dict.fromkeys(recorded, "")}, "orders": {"items": done}}
            return proof_repair.may_correct(mock.Mock(
                m=m, item={"by": "vibe", **item}, order=mock.Mock(kind=kind, proof=proof),
                ctx=mock.Mock(repo=p.repo), before={TEST: "", "lib/util.py": ""}))

        self.assertEqual(asked(), [TEST])
        self.assertEqual(asked(used=2, kind="fix"), [TEST])
        closed = {
            "present at quality_base": {"base": with_it},
            "recorded in the baseline": {"recorded": (TEST,)},
            "no start to compare with": {"base": ""},
            "a start git cannot list": {"base": "0" * 40},
            "the fourth repair of a batch": {"used": proof_repair.MAX_REPAIRS},
            "asked before": {"repair": "asked"},
            "the Claude Code backup": {"by": "claude"},
            "a test order": {"kind": "test"},
            "a proof that is not read": {"proof": f"python3 -c 'import {TEST}'"},
            "a proof that does not name it": {"proof": "python3 -m unittest tests.test_other"},
        }
        for name, given in closed.items():
            with self.subTest(name=name):
                self.assertEqual(asked(**given), [])

    def test_the_claude_code_backup_is_offered_no_repair(self) -> None:
        p = self.faulty(approver={"files": {"lib/calc.py": CODE, TEST: FIXED}, "text": "TEST WRONG: no such call"})
        tc._refuse_vibe()
        p.scenario({**tc._room(), "claude": {"files": {"lib/calc.py": CODE, TEST: FIXED},
                                             "text": "TEST WRONG: no such call"}})
        self.assertEqual(self.built(p)[0][0], "returned")
        self.assertEqual(p.items()[0]["by"], "claude")
        self.assert_kept(p)
        self.assertNotIn("repair", p.items()[0])
        self.assertEqual(p.runs("test-approver"), [])
        self.assertNotIn("## If a test itself is wrong", p.calls("claude")[0]["argv"][2])


if __name__ == "__main__":
    unittest.main()
