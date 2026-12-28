"""Zero-token tests for proof_breaks.py."""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import proof_breaks as pb

PYTHON = '''\
def check(a, b):
    """True when a == b and not None; a < b."""
    note = "x != y or z > 0"  # a == b and not c
    shout = f"{a == b} and {a!r}"
    if a == b and b is not None:
        return not a
    return (a < b or a >= 2) and (a > 0 or b <= 1) and a != 3
'''
SCRIPT = """\
// a === b
/* c && d */
 * e || f
const s = "g === h";
const t = `i > j`;
const u = 1; // k < l
if (a === b && c) {
  if (d !== e) return f || g;
  return h < i ? j > k : l <= m;
}
x = y >= z;
const v = w<x>(y) && z;
"""


def _changes(found) -> list:
    return [(broken.line, broken.was, broken.now) for broken in found]


class PlacesTests(unittest.TestCase):
    def test_python_breaks_only_code(self) -> None:
        found = pb.places("bridge/x.py", "", PYTHON)
        self.assertEqual(_changes(found), [
            (5, "==", "!="), (5, "and", "or"), (5, "not", ""), (6, "not", ""),
            (7, "<", ">="), (7, "or", "and"), (7, ">=", "<"), (7, "and", "or"), (7, ">", "<="), (7, "or", "and"),
            (7, "<=", ">"), (7, "and", "or"), (7, "!=", "==")])
        lines = PYTHON.split("\n")
        for broken in found:
            changed = [(i, text) for i, (was, text) in enumerate(zip(lines, broken.text.split("\n")), 1) if was != text]
            self.assertEqual([i for i, _ in changed], [broken.line])
            self.assertEqual(broken.path, "bridge/x.py")
            ast.parse(broken.text)
        self.assertIn("    if a == b and b is None:\n", found[2].text)
        self.assertIn("        return a\n", found[3].text)

    def test_python_not_before_a_bracket_and_in(self) -> None:
        found = pb.places("a.py", "", "x = not(a) if b not in c else d\n")
        self.assertEqual([broken.text for broken in found],
                         ["x = (a) if b not in c else d\n", "x = not(a) if b in c else d\n"])

    def test_a_file_that_does_not_parse_has_no_places(self) -> None:
        self.assertEqual(pb.places("a.py", "", "if a == b:\n"), [])
        self.assertEqual(pb.places("a.py", "", 'x = "a == b\n'), [])

    def test_script_breaks_one_operator_a_line(self) -> None:
        found = pb.places("web/src/x.tsx", "", SCRIPT)
        self.assertEqual(_changes(found), [
            (7, "===", "!=="), (8, "!==", "==="), (9, "<", ">="), (11, ">=", "<"), (12, "&&", "||")])
        self.assertIn("\nif (a !== b && c) {\n", found[0].text)
        self.assertEqual(len(found[0].text), len(SCRIPT))
        swapped = pb.places("a.js", "", " x > y\n x <= y\n x || y\n")
        self.assertEqual(_changes(swapped), [(1, ">", "<="), (2, "<=", ">"), (3, "||", "&&")])

    def test_only_new_and_changed_lines(self) -> None:
        old = "a = 1 == 1\nb = 2 == 2\n"
        new = "a = 1 == 1\nc = 3 == 3\nb = 2 == 2\nd = 4 == 4\n"
        self.assertEqual([broken.line for broken in pb.places("a.py", old, new)], [2, 4])
        self.assertEqual(pb.places("a.py", new, new), [])
        self.assertEqual([broken.line for broken in pb.places("a.ts", "x == y\n", "x == y\nif (a === b) {}\n")], [2])

    def test_lines_are_counted_as_the_tokenizer_counts_them(self) -> None:
        new = "a = '\u2028'\r\nb = 1 == 2\r\n"
        found = pb.places("a.py", "a = '\u2028'\r\n", new)
        self.assertEqual(_changes(found), [(2, "==", "!=")])
        self.assertEqual(found[0].text, new.replace("==", "!="))

    def test_test_files_and_other_files_have_no_places(self) -> None:
        for path in ("tests/x.py", "test_x.py", "web/src/__tests__/x.ts", "x.test.tsx", "docs/spec.md", "x.sh"):
            with self.subTest(path=path):
                self.assertEqual(pb.places(path, "", "a = 1 == 1\nif (a === b) {}\n"), [])

    def test_a_break_changes_what_the_code_does(self) -> None:
        found = pb.places("a.py", "", "def big(n):\n    return n > 3\n")
        space: dict = {}
        exec(compile(found[0].text, "a.py", "exec"), space)
        self.assertTrue(space["big"](1))


class SpreadTests(unittest.TestCase):
    def test_evenly_and_always_the_same(self) -> None:
        found = [pb.Break("a.py", line, "==", "!=", "") for line in range(20)]
        chosen = pb.spread(found)
        self.assertEqual([broken.line for broken in chosen], [0, 2, 5, 7, 10, 12, 15, 17])
        self.assertEqual(pb.spread(found), chosen)
        self.assertEqual(pb.spread(chosen), chosen)
        self.assertEqual(pb.spread(found[:3]), found[:3])
        self.assertEqual(len(pb.spread(found, 3)), 3)
        self.assertEqual(pb.spread([]), [])


class LookTests(unittest.TestCase):
    found = [pb.Break("a.py", line, "==", "!=", "") for line in range(5)]

    def test_counts_what_is_not_noticed(self) -> None:
        tried, unnoticed = pb.look(lambda broken: broken.line in (1, 3), lambda: False, self.found)
        self.assertEqual((tried, [broken.line for broken in unnoticed]), (5, [1, 3]))

    def test_no_new_run_after_the_budget(self) -> None:
        clock = [1000.0]
        ran = []

        def run(broken: pb.Break) -> bool:
            ran.append(broken.line)
            clock[0] += pb.BREAKS_BUDGET_S / 2
            return True

        with mock.patch.object(pb.time, "monotonic", lambda: clock[0]):
            tried, unnoticed = pb.look(run, lambda: False, self.found)
        self.assertEqual((ran, tried, len(unnoticed)), ([0, 1], 2, 2))

    def test_no_run_after_a_stop(self) -> None:
        ran: list = []
        self.assertEqual(pb.look(lambda broken: ran.append(1), lambda: True, self.found), (0, []))
        self.assertEqual(ran, [])

    def test_a_run_the_stop_cut_short_is_not_counted(self) -> None:
        for passed, expected in ((False, (1, 0)), (True, (2, 1))):
            ran: list = []

            def run(broken: pb.Break) -> bool:
                ran.append(broken.line)
                return passed and len(ran) == 2

            with self.subTest(passed=passed):
                tried, unnoticed = pb.look(run, lambda: len(ran) >= 2, self.found)
                self.assertEqual((len(ran), tried, len(unnoticed)), (2, *expected))


if __name__ == "__main__":
    unittest.main()
