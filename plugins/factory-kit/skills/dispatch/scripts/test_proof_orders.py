"""Tests before code, end to end: `test-first` orders, the run of a proof before the work and the breaks after it.

With fake_cli.py as Vibe, never the real one. The proofs are real `unittest` runs.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import contractor_box as box
import order_commit
import proof_breaks
import proof_run
import test_contractor as tc
from test_contractor import _build, _Case, _order, _Product

setUpModule, tearDownModule = tc.setUpModule, tc.tearDownModule

PROOF = "python3 -m unittest tests.test_calc"
STUB = "def sign(n):\n    raise NotImplementedError\n"
# Of its three breaks a test of sign(5) == 1 misses one (`or`), and a test that asks only for a true value all three.
CODE = "def sign(n):\n    if n == 7 or n > 100:\n        return 2\n    return 1\n"
WRONG_CODE = "def sign(n):\n    return 0\n"
HEAD = "import unittest\n\nfrom lib.calc import sign\n\n\nclass SignTests(unittest.TestCase):\n    def test_sign(self):\n"
STRONG = HEAD + "        self.assertEqual(sign(5), 1)\n"
WEAK = HEAD + "        self.assertTrue(sign(5))\n"
EMPTY = HEAD + "        self.assertTrue(True)\n"
# For a bug that raises: STUB_BUG breaks today's code, CAUGHT is the form the `test-first` prompt asks for.
STUB_BUG = "def sign(n):\n    return {}[n]\n"
CAUGHT = HEAD + ("        try:\n            self.assertEqual(sign(5), 1)\n"
                 "        except KeyError as error:\n            self.fail(str(error))\n")
HANG = """import pathlib
import time
import unittest


class HangTests(unittest.TestCase):
    def test_hang(self):
        pathlib.Path({pids!r}).write_text("started")
        time.sleep(60)
"""
BEFORE = "## The proof before your work"


def _tests(path: str = "tests/test_calc.py", proof: str = PROOF) -> str:
    return _order("test-first", allow=(path,), proof=proof)


def _code(proof: str = PROOF) -> str:
    return _order("build", allow=("lib/calc.py",), proof=proof)


def _test_file(text: str, path: str = "tests/test_calc.py") -> dict:
    return _build(text, path)


def _calc(text: str = CODE) -> dict:
    return _build(text, "lib/calc.py")


class _Orders(_Case):
    def ready(self, orders: dict, *calls: dict, **files: str) -> _Product:
        p = self.product()
        p.ordered(orders, **{"lib/calc.py": STUB, **files})
        p.scenario({"vibe_calls": list(calls)})
        return p

    def built(self, p: _Product, *extra: str) -> list:
        """Run the batch to its close: (status, note) of each order."""
        self.assertEqual(p.run("--max-steps", "1", *extra), 0)
        return [(i["status"], i["note"]) for i in p.items()]

    def results(self, p: _Product) -> str:
        return p.text(".handoff/work-orders/results.md")

    def prompts(self, p: _Product) -> list:
        return [c["prompt"] for c in p.calls("vibe")]


class TestsFirst(_Orders):
    def test_the_tests_and_then_the_code_end_as_two_commits(self) -> None:
        p = self.ready({"01-t": _tests(), "02-b": _code()}, _test_file(STRONG), _calc())
        self.assertEqual(self.built(p), [("done", ""), ("done", "")])
        log = p.git("log", "--format=%B")
        for marker in ("Factory-Order: m1/r1/b1/01-t\n", "Factory-Order: m1/r1/b1/02-b\n"):
            self.assertIn(marker, log)
        self.assertEqual(p.text("tests/test_calc.py"), STRONG)
        self.assertEqual([tc._option(c["argv"], "--time-limit") for c in p.calls("vibe")], ["1800", "1200"])
        written, built = self.prompts(p)
        self.assertIn(tc.work_orders.FAILING_PROOF + "\n" + PROOF, written)
        self.assertNotIn("and it must pass", written)
        self.assertNotIn(BEFORE, written)
        self.assertIn(f"{BEFORE}\nAn error that is not a failed expectation can mean that the test itself is wrong."
                      f"\n\n### {tc.work_orders.WORDS_HEADING}\n\n    test_sign (tests.test_calc.SignTests.test_sign)"
                      ": NotImplementedError", built)
        first, second = p.items()
        self.assertNotIn("before", first)
        self.assertNotIn("breaks", first)
        self.assertEqual((second["before"], second["breaks"]), ("failed", [3, 1]))
        self.assert_clean(p)

    def test_a_test_that_passes_on_the_stub_is_refused_and_vibe_is_told_why(self) -> None:
        p = self.ready({"01-t": _tests()}, _test_file(EMPTY), _test_file(STRONG))
        self.assertEqual(self.built(p), [("done", "")])
        again = self.prompts(p)[1].split("## Problems with the earlier attempt")[1]
        self.assertIn(tc.contractor.UNFIT, again)
        self.assertIn("    1 of 1 tests passed or were skipped", again)
        self.assertEqual(p.items()[0]["attempts"], 2)
        self.assertEqual(p.git("log", "--format=%B").count("Factory-Order: "), 1)
        self.assert_clean(p)

    def test_a_test_for_a_bug_that_raises_must_catch_the_error_and_fail(self) -> None:
        fix = _order("fix", allow=("lib/calc.py",), proof=PROOF)
        p = self.ready({"01-t": _tests(), "02-f": fix}, _test_file(STRONG), _test_file(CAUGHT), _calc(),
                       **{"lib/calc.py": STUB_BUG})
        self.assertEqual(self.built(p), [("done", ""), ("done", "")])
        first, second, _ = self.prompts(p)
        self.assertIn("catch it in the test and fail there: `self.fail(...)` in Python, `expect.fail(...)` in vitest",
                      first)
        again = second.split("## Problems with the earlier attempt")[1]
        self.assertIn("test_sign (tests.test_calc.SignTests.test_sign): KeyError: 5", again)
        self.assertEqual([i["attempts"] for i in p.items()], [2, 1])
        self.assertEqual(p.text("tests/test_calc.py"), CAUGHT)
        self.assertEqual(p.text("lib/calc.py"), CODE)
        self.assert_clean(p)

    def test_a_test_that_git_has_does_not_hold_a_build_back(self) -> None:
        new = _tests("tests/**", "python3 -m unittest tests.test_new")
        attempts = [_test_file(EMPTY, "tests/test_new.py")] * 2
        p = self.ready({"01-t": new, "02-b": _code()}, *attempts, _calc(), **{"tests/test_calc.py": STRONG})
        self.assertEqual(self.built(p), [("returned", tc.contractor.UNFIT), ("done", "")])
        self.assertEqual(len(p.calls("vibe")), 3)

    def test_a_build_whose_tests_were_returned_starts_no_session(self) -> None:
        folder = _tests("tests/unit/**", "python3 -m unittest tests.unit.test_calc")
        cases = ((_tests(), PROOF), (folder, "python3 -m unittest tests.unit.test_calc"))
        for order, proof in cases:
            with self.subTest(proof=proof):
                path = proof.split()[-1].replace(".", "/") + ".py"
                p = self.ready({"01-t": order, "02-b": _code(proof)}, *[_test_file(EMPTY, path)] * 2)
                self.assertEqual(self.built(p), [("returned", tc.contractor.UNFIT),
                                                 ("returned", tc.contractor.UNWRITTEN)])
                self.assertEqual(len(p.calls("vibe")), 2)
                self.assertEqual(p.items()[1]["attempts"], 0)
                self.assertIn(f"- note: {tc.contractor.UNWRITTEN}", self.results(p))


class RefusedTests(_Orders):
    """A `test-first` order that was refused when the batch opened has not written its tests either."""

    def test_a_build_after_a_refused_one_starts_no_session(self) -> None:
        unread = json.dumps({"kind": "test-first", "allow": [5, None, "tests/test_calc.py"]})
        for name, order in (("01-t", _tests(proof="pytest")), ("01-t", unread), ("Tests", _tests())):
            with self.subTest(name=name, order=order):
                p = self.ready({name: order, "02-b": _code()}, _calc())
                self.built(p)
                build = next(i for i in p.items() if i["id"] == "02-b")
                self.assertEqual((build["status"], build["note"], build["attempts"]),
                                 ("returned", tc.contractor.UNWRITTEN, 0))
                self.assertEqual(p.calls("vibe"), [])

    def test_a_refused_order_that_does_not_say_so_holds_nothing_back(self) -> None:
        allow = ["tests/test_calc.py"]
        said = ("{", "[1]", '"test-first"', "null", json.dumps({"kind": "test-first", "allow": allow[0]}),
                json.dumps({"kind": "test-first"}), json.dumps({"allow": allow}),
                json.dumps({"kind": ["test-first"], "allow": allow}), json.dumps({"kind": "test", "allow": allow}))
        orders = {f"{number:02}-x": text for number, text in enumerate(said[:7], 1)}
        for batch in (orders, {f"{number:02}-x": text for number, text in enumerate(said[7:], 1)}):
            with self.subTest(first=batch["01-x"]):
                p = self.ready({**batch, "08-b": _code()}, _calc(), **{"tests/test_calc.py": STRONG})
                self.assertEqual(self.built(p)[-1], ("done", ""))
                self.assertEqual({i["status"] for i in p.items()[:-1]}, {"refused"})


class BeforeTheWork(_Orders):
    def test_a_proof_that_passes_before_the_work_is_said_in_the_results(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(), **{"lib/calc.py": CODE.replace("100", "99"),
                                                     "tests/test_calc.py": STRONG})
        self.assertEqual(self.built(p), [("done", "")])
        self.assertEqual(p.items()[0]["before"], "passed")
        self.assertIn("- note: none\n- proof before the work: passed\n", self.results(p))
        self.assertNotIn(BEFORE, self.prompts(p)[0])

    def test_it_runs_before_the_first_attempt_only(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(WRONG_CODE), _calc(), **{"tests/test_calc.py": STRONG})
        self.assertEqual(self.built(p), [("done", "")])
        first, second = self.prompts(p)
        self.assertIn(BEFORE, first)
        self.assertNotIn(BEFORE, second)
        self.assertEqual(p.items()[0]["before"], "failed")
        self.assertNotIn("proof before", self.results(p))

    def test_a_pause_during_it_gives_the_attempt_back(self) -> None:
        p = self.product()
        started = p.root / "started"
        p.ordered({"01-b": _code()}, **{"lib/calc.py": STUB, "tests/test_calc.py": HANG.format(pids=str(started))})

        def pause() -> None:
            until = time.monotonic() + 30
            while not started.exists() and time.monotonic() < until:
                time.sleep(0.05)
            tc.dispatcher.main(["pause", str(p.repo)])

        asker = threading.Thread(target=pause)
        asker.start()
        try:
            self.assertEqual(p.run(), 0)
        finally:
            asker.join()
        item = p.items()[0]
        self.assertEqual((p.state()["status"], item["status"], item["attempts"]), ("paused", "waiting", 0))
        self.assertNotIn("before", item)
        self.assertEqual(p.calls("vibe"), [])
        self.assert_clean(p)

    def test_an_error_of_the_script_skips_it(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(), **{"tests/test_calc.py": STRONG})
        with mock.patch.object(proof_run, "report", side_effect=tc.handoff.HandoffError("no lock")):
            self.assertEqual(self.built(p), [("done", "")])
        self.assertNotIn(BEFORE, self.prompts(p)[0])
        self.assertNotIn("before", p.items()[0])
        self.assertNotIn("breaks", p.items()[0])

    def test_a_crash_during_it_counts_the_attempt_and_the_order_finishes(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(), **{"tests/test_calc.py": STRONG})
        with mock.patch.object(proof_run, "report", side_effect=SystemExit(9)):
            self.assertRaises(SystemExit, p.run, "--max-steps", "1")
        self.assertEqual((p.items()[0]["status"], p.items()[0]["attempts"]), ("running", 1))
        self.assertEqual(self.built(p), [("done", "")])  # an item without the new keys
        self.assertEqual(p.items()[0]["attempts"], 2)
        self.assertNotIn("before", p.items()[0])


class Breaks(_Orders):
    def test_a_weak_test_is_reported_and_the_order_stays_done(self) -> None:
        for proof_text, count, more in ((STRONG, 1, ""), (WEAK, 3, "; order more cases")):
            with self.subTest(count=count):
                p = self.ready({"01-b": _code()}, _calc(), **{"tests/test_calc.py": proof_text})
                self.assertEqual(self.built(p), [("done", "")])
                self.assertEqual(p.items()[0]["breaks"], [3, count])
                text = self.results(p)
                self.assertIn(f"- broken on purpose: {count} of 3 not noticed{more}\n", text)
                self.assertIn(f"### {tc.work_orders.WORDS_HEADING}\n\n    lib/calc.py:2: ", text)
                self.assertIn("    lib/calc.py:2: or became and", text)
                self.assertEqual(p.text("lib/calc.py"), CODE)
                self.assert_clean(p)

    def test_a_pause_after_the_commit_tries_no_break(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(), **{"tests/test_calc.py": WEAK})
        real = order_commit.commit

        def commit(*args):
            made = real(*args)
            tc.dispatcher.request_pause(p.repo / ".factory")
            return made

        with mock.patch.object(order_commit, "commit", commit):
            self.assertEqual(p.run(), 0)
        self.assertEqual((p.state()["status"], p.items()[0]["status"]), ("paused", "done"))
        self.assertNotIn("breaks", p.items()[0])
        self.assert_clean(p)

    def test_a_crash_in_them_leaves_the_order_done_by_its_commit(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(), **{"tests/test_calc.py": WEAK})
        with mock.patch.object(proof_breaks, "look", side_effect=SystemExit(9)):
            self.assertRaises(SystemExit, p.run, "--max-steps", "1")
        self.assertEqual(self.built(p), [("done", "")])
        self.assertEqual((p.items()[0]["attempts"], len(p.calls("vibe"))), (1, 1))
        self.assertEqual(p.items()[0]["commit"], p.git("rev-parse", "HEAD").strip())
        self.assertNotIn("breaks", p.items()[0])

    def test_an_error_in_them_leaves_the_order_done(self) -> None:
        p = self.ready({"01-b": _code()}, _calc(), **{"tests/test_calc.py": WEAK})
        with mock.patch.object(proof_breaks, "places", side_effect=RuntimeError("unexpected")):
            self.assertEqual(self.built(p), [("done", "")])
        self.assertEqual(p.items()[0]["commit"], p.git("rev-parse", "HEAD").strip())
        self.assertNotIn("breaks", p.items()[0])
        self.assertNotIn("broken on purpose", self.results(p))

    def test_a_proof_that_is_not_read_behaves_as_before(self) -> None:
        p = self.ready({"01-a": _order()}, _build())
        with mock.patch.object(proof_run, "report", side_effect=AssertionError("never read")):
            self.assertEqual(self.built(p), [("done", "")])
        self.assertFalse({"before", "breaks", "repair"} & set(p.items()[0]))
        self.assertIn(f"## Proof\nA script runs this command after you finish, and it must pass:\n{tc.PROOF_OK}\n",
                      self.prompts(p)[0])
        self.assertNotIn(BEFORE, self.prompts(p)[0])


@unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
class UnderTheProofLock(_Orders):
    """The runs that are read, and the breaks, in the proof's real lock."""
    locked = True

    def test_the_tests_and_the_code_pass_under_it(self) -> None:
        p = self.ready({"01-t": _tests(), "02-b": _code()}, _test_file(STRONG), _calc())
        with mock.patch.object(box, "vibe_guard", lambda *a, **k: []):
            self.assertEqual(self.built(p), [("done", ""), ("done", "")])
        self.assertEqual((p.items()[1]["before"], p.items()[1]["breaks"]), ("failed", [3, 1]))


if __name__ == "__main__":
    unittest.main()
