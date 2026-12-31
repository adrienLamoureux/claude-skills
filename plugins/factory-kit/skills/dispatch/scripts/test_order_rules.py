"""Unit tests for order_rules.py (C3): size, sensitive work, who decides, and reading the answer."""
from __future__ import annotations

import dataclasses
import inspect
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import capacity
import contractor
import order_judge
import order_rules as rules
import work_orders as wo

BASE = wo.Order(id="18-test-ideas-backend-suite", sha256="", kind="test", title="Test the ideas backend",
                goal="One case per line.", allow=("tests/a.py", "tests/b.py", "tests/c.py"), read=(),
                proof="python3 -m unittest tests.a")
# (kind, entries in `allow`) of m5's orders 01 to 20. 03, 06 to 09, 11 and 12 are stand-ins: small ones.
M5 = [("build", 2), ("build", 2), ("build", 1), ("build", 3), ("build", 4), ("build", 2), ("build", 1), ("build", 2),
      ("build", 2), ("build", 3), ("build", 2), ("build", 2), ("fix", 4), ("test", 3), ("test", 3), ("fix", 2),
      ("fix", 2), ("test", 3), ("review", 0), ("review", 0)]
ITEM = {"id": BASE.id, "kind": "test", "status": "returned", "by": "vibe", "attempts": 2}


def order(**changes: object) -> wo.Order:
    return dataclasses.replace(BASE, **changes)


def part(*allow: str, **changes: object) -> dict:
    return {"title": "One suite", "goal": "Cases.\nMore cases.", "allow": list(allow), "read": [],
            "proof": "python3 -m unittest tests.a", **changes}


def block(**changes: object) -> str:
    data = {"decision": "split", "reason": "three suites", "advice": "", "parts": [], **changes}
    return f"I looked.\n\n```json\n{json.dumps(data, indent=1)}\n```\n"


def split(source: wo.Order, *parts: dict, used: int = 20) -> dict:
    return rules.part_files(source, rules.read_answer(block(parts=list(parts)), ("split",)), set(range(1, used + 1)))


class Rules(unittest.TestCase):
    def test_which_of_m5_orders_are_too_large(self) -> None:
        large = [n for n, (kind, count) in enumerate(M5, 1)
                 if rules.too_large(order(kind=kind, allow=tuple(f"f{i}" for i in range(count))))]
        self.assertEqual([4, 5, 10, 14, 15, 18], large)
        self.assertEqual("", rules.too_large(order(allow=("tests/**",))))

    def test_sensitive_words(self) -> None:
        plain = order(allow=("web/author.py",), title="Show the authors")
        self.assertEqual("", rules.sensitive(plain, "routine"))
        self.assertTrue(rules.sensitive(plain, "sensitive"))
        for changes in ({"allow": ("web/login.py",)}, {"title": "Store API keys"}, {"allow": ("a/sign_in.ts",)},
                        {"proof": "python3 -m unittest tests.test_payments"}, {"title": "OAuth2 and home addresses"}):
            self.assertTrue(rules.sensitive(order(**changes), ""), changes)
        for name in ("LoginForm.tsx", "useAuth.ts", "PaymentPage.tsx", "signIn.ts", "signin.py",
                     "apiKey.ts", "creditCard.tsx", "bankAccount.py"):
            self.assertTrue(rules.sensitive(order(allow=(f"src/{name}",)), ""), name)
        for name in ("author.py", "AuthorList.tsx"):
            self.assertEqual("", rules.sensitive(order(allow=(f"src/{name}",)), ""), name)
        quiet = order(goal="Never log in; keep no password.")
        self.assertEqual("", rules.sensitive(quiet, ""))
        self.assertEqual(["log in", "password"], rules.goal_words(quiet))

    def test_notes_are_read_as_contractor_and_capacity_write_them(self) -> None:
        self.assertEqual(("cannot", ""), rules.case(contractor.IMPOSSIBLE))
        self.assertEqual(("proof", ""), rules.case(contractor.UNFIT))
        source = inspect.getsource(contractor) + inspect.getsource(order_judge)
        for words, kind in (('"the proof failed"', "proof"), ("rule(s) of the work order were broken", "rules"),
                            ("code rule(s) were broken", "rules")):
            self.assertIn(words, source)
            self.assertEqual((kind, ""), rules.case(words.strip('"') if kind == "proof" else f"2 {words}"))
        for outcome, code, name in [(o, 0, o) for o in capacity.LIMIT_OUTCOMES] + [(None, 124, "time limit")]:
            note = capacity.classify_vibe({"outcome": outcome}, code)["reason"]
            self.assertEqual(("limit", name), rules.case(note))
        self.assertEqual(("other", ""), rules.case(contractor.UNWRITTEN))

    def test_who_decides(self) -> None:
        self.assertEqual("", rules.for_agy(ITEM, BASE, "routine", True))
        for changes in ({"kind": "review"}, {"kind": "design"}, {"status": "refused"}, {"of": "17-x"},
                        {"decision": "retry"}, {"by": "claude"}, {"by": "", "attempts": 0}, {"attempts": 0}):
            self.assertTrue(rules.for_agy({**ITEM, **changes}, BASE, "routine", True), changes)
        self.assertTrue(rules.for_agy(ITEM, None, "", True))
        self.assertTrue(rules.for_agy(ITEM, BASE, "sensitive", True))
        self.assertTrue(rules.for_agy(ITEM, BASE, "", False))

        self.assertEqual(("retry", "test", "split", "agy"), rules.choices(BASE, True))
        self.assertEqual(("retry", "agy"), rules.choices(order(allow=("a.py",)), False))
        self.assertIn("split", rules.choices(order(allow=("tests/**",)), False))

    def test_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".handoff" / rules.LABELS_FILE
            self.assertEqual({}, rules.read_labels(Path(tmp)))
            path.parent.mkdir()
            path.write_text('{"01-a": {"level": "sensitive"}, "02-b": "hard", "03-c": {"level": 1}}', encoding="utf-8")
            self.assertEqual({"01-a": "sensitive"}, rules.read_labels(Path(tmp)))
            for broken in ("[1]", "{", "[" * 100_000):
                path.write_text(broken, encoding="utf-8")
                self.assertEqual({}, rules.read_labels(Path(tmp)))


class Answers(unittest.TestCase):
    def test_what_is_and_is_no_answer(self) -> None:
        text = "```json\n{}\n```\nthen\n" + block(decision="retry", advice="Smaller steps.\nThen test.")
        answer = rules.read_answer(text, ("retry", "agy"))
        self.assertEqual(("retry", "Smaller steps.\nThen test.", ()), (answer.decision, answer.advice, answer.parts))
        good = block(decision="retry")
        bad = [good + "Done.", "no block", good.replace('"advice"', '"extra"'), block(decision="split"),
               block(decision="retry", reason="two\nlines"), block(decision="retry", reason="x\u2028y"),
               block(decision="retry", advice="x" * (rules.MAX_ADVICE + 1)), block(decision="retry", advice="a\x1b"),
               block(decision="retry", parts=[part("tests/a.py")]), block(decision=["retry"]),
               "```json\n" + "[" * 100_000 + "\n```"]
        for text in bad:
            with self.assertRaises(ValueError, msg=text[:200]):
                rules.read_answer(text, ("retry", "split"))

    def test_a_split_makes_orders_that_are_read(self) -> None:
        files = split(BASE, part("tests/a.py"), part("tests/b.py"), part("tests/c.py"))
        self.assertEqual([f"{n}-test-ideas-backend-suite-{i}" for i, n in enumerate((21, 22, 23), 1)], list(files))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / ".handoff" / wo.ORDERS_DIR
            folder.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True, capture_output=True)
            for oid, text in files.items():
                (folder / f"{oid}.json").write_text(text, encoding="utf-8")
            orders, refused = wo.read_orders(Path(tmp))
        self.assertEqual(({}, list(files), ["test"] * 3), (refused, [o.id for o in orders], [o.kind for o in orders]))
        free = split(order(kind="fix", critical=False), part("tests/a.py"), part("tests/b.py", "tests/c.py", title="Rest"))
        self.assertEqual([False] * 2, [json.loads(text).get("critical") for text in free.values()])
        self.assertNotIn("critical", "".join(files.values()))
        long = order(id="03-" + "a" * 39 + "-b", kind="fix", allow=("web/**",))
        self.assertIn("01-" + "a" * 39 + "-1", split(long, part("web/x.ts", "web/y/**"), part("web/z.ts"), used=0))

    def test_a_split_that_is_refused(self) -> None:
        a, b, c = (part(path) for path in BASE.allow)
        both = part("tests/b.py", "tests/c.py")
        bad = {
            "one part": [part(*BASE.allow)], "five parts": [a, b, c, a, b], "drops a file": [a, b],
            "adds a file": [a, b, c, part("tests/d.py")], "shares a file": [a, b, c, part("tests/a.py")],
            "too large": [a, both], "sensitive": [a, b, part("tests/c.py", title="Check the password")],
            "climbs out": [a, b, part("tests/../c.py")], "extra key": [a, b, dict(c, kind="fix")],
        }
        for name, parts in bad.items():
            with self.assertRaises(ValueError, msg=name):
                split(BASE, *parts)
        self.assertEqual(3, len(split(BASE, a, part("tests/b.py", read=["app/[id]/page.tsx"]), c)))
        folder = order(kind="fix", allow=("web/**",))
        for one, two in (("web/**", "web/a.ts"), ("web/A.ts", "web/a.ts"), ("web/a.ts", "webx/a.ts")):
            with self.assertRaises(ValueError, msg=two):
                split(folder, part(one), part(two))
        with self.assertRaises(ValueError):
            split(BASE, a, b, c, used=97)


if __name__ == "__main__":
    unittest.main()
