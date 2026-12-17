"""Tests for store.py: validation, persistence, current() order, transitions, verdicts.

Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_store.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from store import Store, StoreError, parse_verdict  # noqa: E402

TEST = "python3 -m unittest spec.test_a tests.test_basic"


def ticket(tid: str = "alpha", **over) -> dict:
    t = {"id": tid, "title": f"Title {tid}", "body": f"Body {tid}.", "owns": ["pkg/a.py", "pkg/b.py"],
         "test": TEST}
    t.update(over)
    return t


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def make(self, *tickets: dict) -> Store:
        src = self.dir / "seed.json"
        src.write_text(json.dumps({"version": 1, "tickets": list(tickets) or [ticket()]}))
        return Store.seed(self.dir / "state" / "tickets.json", src)

    def states(self, store: Store) -> list[str]:
        return [f"{t['id']}={t['state']}" for t in store.tickets]


class SeedTests(Base):
    def seed_error(self, *tickets: dict) -> None:
        src = self.dir / "bad.json"
        src.write_text(json.dumps({"version": 1, "tickets": list(tickets)}))
        with self.assertRaises(StoreError):
            Store.seed(self.dir / "t.json", src)
        self.assertFalse((self.dir / "t.json").exists())

    def test_bad_ids(self) -> None:
        for bad in ("Alpha", "a_b", "a--b", "-a", "a-", "", "a b"):
            self.seed_error(ticket(bad))

    def test_duplicate_id(self) -> None:
        self.seed_error(ticket("a"), ticket("a"))

    def test_empty_owns_and_missing_test(self) -> None:
        self.seed_error(ticket(owns=[]))
        self.seed_error(ticket(owns=["ok", 3]))
        self.seed_error(ticket(test=""))
        bad = ticket()
        del bad["test"]
        self.seed_error(bad)

    def test_bad_max_lines(self) -> None:
        for bad in (0, -1, "5", True, 1.5):
            self.seed_error(ticket(max_lines=bad))

    def test_defaults_added(self) -> None:
        t = self.make(ticket(), ticket("beta", max_lines=60)).tickets
        self.assertEqual((t[0]["max_lines"], t[1]["max_lines"]), (200, 60))
        self.assertEqual((t[0]["state"], t[0]["round"], t[0]["tier"], t[0]["judged"]), ("todo", 1, 0, False))
        self.assertEqual((t[0]["last_failure"], t[0]["commit"], t[0]["parent"], t[0]["note"]), ([], "", "", ""))

    def test_unusable_files(self) -> None:
        with self.assertRaises(StoreError):
            Store(self.dir / "missing.json")
        bad = self.dir / "bad.json"
        for text in ("not json", '{"version": 2, "tickets": []}', '{"version": 1}'):
            bad.write_text(text)
            with self.assertRaises(StoreError):
                Store(bad)


class PersistTests(Base):
    def test_save_reload_is_atomic(self) -> None:
        store = self.make(ticket("a"), ticket("b"))
        store.mark("a", "build", "why")
        again = Store(store.path)
        self.assertEqual(again.tickets, store.tickets)
        self.assertEqual(again.get("a")["note"], "why")
        self.assertEqual(sorted(p.name for p in store.path.parent.iterdir()), ["tickets.json"])

    def test_get_unknown_and_bad_state(self) -> None:
        store = self.make()
        with self.assertRaises(StoreError):
            store.get("nope")
        with self.assertRaises(StoreError):
            store.mark("alpha", "weird")

    def test_gate_passed_and_blocked(self) -> None:
        store = self.make(ticket("a"), ticket("b"))
        store.gate_failed("a", ["x"])
        store.gate_passed("a", "abc123")
        a = Store(store.path).get("a")
        self.assertEqual((a["state"], a["commit"], a["last_failure"]), ("done", "abc123", []))
        store.mark("b", "needs-user")
        self.assertEqual([t["id"] for t in store.blocked()], ["b"])


class CurrentTests(Base):
    def test_gate_first_then_list_order(self) -> None:
        store = self.make(ticket("a"), ticket("b"), ticket("c"))
        self.assertEqual(store.current()["id"], "a")
        store.mark("a", "done")
        store.mark("b", "judge")
        self.assertEqual(store.current()["id"], "b")
        store.mark("c", "gate")
        self.assertEqual(store.current()["id"], "c")

    def test_blocked_and_terminal_skipped(self) -> None:
        store = self.make(ticket("a"), ticket("b"), ticket("c"))
        store.mark("a", "needs-user")
        store.mark("b", "dropped")
        self.assertEqual(store.current()["id"], "c")
        store.mark("c", "done")
        self.assertIsNone(store.current())

    def test_split_parent_waits_for_children(self) -> None:
        store = self.make(ticket("a"), ticket("z"))
        store.apply_verdict("a", {"action": "split", "reason": "r", "tickets": [
            {"id": "a1", "title": "t", "body": "b", "owns": ["pkg/a.py"]},
            {"id": "a2", "title": "t", "body": "b", "owns": ["pkg/b.py"]}]})
        self.assertEqual(store.current()["id"], "a1")
        store.mark("a1", "done")
        self.assertEqual(store.current()["id"], "a2")
        store.mark("a2", "needs-user")
        self.assertEqual(store.current()["id"], "z")
        self.assertEqual(store.get("a")["state"], "split")
        store.mark("a2", "dropped")
        store.mark("z", "done")
        self.assertEqual(store.current()["id"], "a")
        self.assertEqual(Store(store.path).get("a")["state"], "gate")


class GateFailedTests(Base):
    def test_todo_then_judge_then_needs_user(self) -> None:
        store = self.make()
        self.assertEqual(store.gate_failed("alpha", ["l1"]), "todo")
        t = store.get("alpha")
        self.assertEqual((t["round"], t["tier"], t["gate_failures"]), (2, 1, 1))
        self.assertEqual(store.gate_failed("alpha", ["l2"]), "judge")
        self.assertEqual((t["round"], t["tier"], t["gate_failures"]), (2, 2, 2))
        store.apply_verdict("alpha", {"action": "sharpen", "body": "new", "reason": "r"})
        self.assertEqual((t["state"], t["judged"], t["gate_failures"], t["round"]), ("todo", True, 0, 3))
        self.assertEqual(store.gate_failed("alpha", ["l3"]), "needs-user")
        self.assertEqual(t["note"], "failed the gate after the judge")
        self.assertEqual((t["tier"], t["last_failure"]), (3, ["l3"]))
        self.assertEqual(Store(store.path).get("alpha"), t)

    def test_last_failure_capped_at_40(self) -> None:
        store = self.make()
        store.gate_failed("alpha", [f"line {i}" for i in range(100)])
        lines = store.get("alpha")["last_failure"]
        self.assertEqual((len(lines), lines[0], lines[-1]), (40, "line 0", "line 39"))


class VerdictTests(Base):
    def split_verdict(self, *kids: dict) -> dict:
        return {"action": "split", "reason": "r", "tickets": list(kids)}

    def kid(self, tid: str, **over) -> dict:
        k = {"id": tid, "title": "T", "body": "B", "owns": ["pkg/a.py"]}
        k.update(over)
        return k

    def test_sharpen(self) -> None:
        store = self.make()
        store.gate_failed("alpha", ["x"])
        self.assertEqual(store.apply_verdict("alpha", {"action": "sharpen", "body": "New body", "title": "New",
                                                       "reason": "r"}), "todo")
        t = store.get("alpha")
        self.assertEqual((t["body"], t["title"], t["judged"], t["gate_failures"], t["last_failure"]),
                         ("New body", "New", True, 0, []))
        store.apply_verdict("alpha", {"action": "sharpen", "body": "Third", "reason": "r"})
        self.assertEqual((t["body"], t["title"]), ("Third", "New"))

    def test_sharpen_needs_body(self) -> None:
        store = self.make()
        before = json.dumps(store.tickets)
        for bad in ({"action": "sharpen"}, {"action": "sharpen", "body": "  "},
                    {"action": "sharpen", "body": "ok", "title": ""}):
            with self.assertRaises(StoreError):
                store.apply_verdict("alpha", bad)
        self.assertEqual(json.dumps(store.tickets), before)

    def test_split_inserts_and_inherits(self) -> None:
        store = self.make(ticket("a", max_lines=60), ticket("z"))
        store.gate_failed("a", ["x"])
        store.gate_failed("a", ["y"])
        self.assertEqual(store.apply_verdict("a", self.split_verdict(
            self.kid("a1"), self.kid("a2", owns=["pkg/a.py", "pkg/b.py"], test="python3 -m unittest spec.test_a.One"))),
            "split")
        self.assertEqual(self.states(store), ["a=split", "a1=todo", "a2=todo", "z=todo"])
        a1, a2 = store.get("a1"), store.get("a2")
        self.assertEqual((a1["test"], a1["max_lines"], a1["tier"], a1["judged"], a1["parent"]), (TEST, 60, 2, True, "a"))
        self.assertEqual((a1["round"], a1["gate_failures"], a1["last_failure"], a1["commit"]), (1, 0, [], ""))
        self.assertEqual(a2["test"], "python3 -m unittest spec.test_a.One")
        self.assertEqual(Store(store.path).tickets, store.tickets)

    def test_split_rejections_leave_store_unchanged(self) -> None:
        store = self.make(ticket("a"), ticket("taken"))
        before = json.dumps(store.tickets)
        bad = {
            "one child": self.split_verdict(self.kid("a1")),
            "five children": self.split_verdict(*[self.kid(f"a{i}") for i in range(5)]),
            "id clash": self.split_verdict(self.kid("a1"), self.kid("taken")),
            "same id twice": self.split_verdict(self.kid("a1"), self.kid("a1")),
            "bad id": self.split_verdict(self.kid("a1"), self.kid("A2")),
            "list id": self.split_verdict(self.kid("a1"), self.kid(["a"])),
            "dict id": self.split_verdict(self.kid("a1"), self.kid({"a": 1})),
            "int id": self.split_verdict(self.kid("a1"), self.kid(7)),
            "null id": self.split_verdict(self.kid("a1"), self.kid(None)),
            "list test": self.split_verdict(self.kid("a1"), self.kid("a2", test=["x"])),
            "int title": self.split_verdict(self.kid("a1"), self.kid("a2", title=5)),
            "string owns": self.split_verdict(self.kid("a1"), self.kid("a2", owns="pkg/a.py")),
            "owns not subset": self.split_verdict(self.kid("a1"), self.kid("a2", owns=["pkg/c.py"])),
            "empty owns": self.split_verdict(self.kid("a1"), self.kid("a2", owns=[])),
            "empty body": self.split_verdict(self.kid("a1"), self.kid("a2", body="")),
            "test prefix": self.split_verdict(self.kid("a1"), self.kid("a2", test="pytest spec/test_a.py")),
            "empty test": self.split_verdict(self.kid("a1"), self.kid("a2", test="")),
            "no tickets key": {"action": "split"},
        }
        for name, verdict in bad.items():
            with self.subTest(name), self.assertRaises(StoreError):
                store.apply_verdict("a", verdict)
            self.assertEqual(json.dumps(store.tickets), before, name)

    def test_drop(self) -> None:
        store = self.make()
        self.assertEqual(store.apply_verdict("alpha", {"action": "drop", "reason": "out of scope"}), "dropped")
        t = Store(store.path).get("alpha")
        self.assertEqual((t["state"], t["note"]), ("dropped", "out of scope"))
        self.assertIsNone(store.current())

    def test_unknown_action_unchanged(self) -> None:
        store = self.make()
        before = json.dumps(store.tickets)
        for bad in ({"action": "explode"}, {}, {"action": None}):
            with self.assertRaises(StoreError):
                store.apply_verdict("alpha", bad)
        self.assertEqual(json.dumps(store.tickets), before)


class AddTests(Base):
    def test_add_appends_and_skips_present(self) -> None:
        store = self.make(ticket("alpha"))
        self.assertEqual(store.add([ticket("alpha"), ticket("beta"), ticket("gamma")]), ["beta", "gamma"])
        self.assertEqual(self.states(store), ["alpha=todo", "beta=todo", "gamma=todo"])
        self.assertEqual(store.get("beta")["round"], 1)
        self.assertEqual(Store(store.path).get("gamma")["max_lines"], 200)
        self.assertEqual(store.add([ticket("beta")]), [])

    def test_add_rejects_before_any_change(self) -> None:
        store = self.make(ticket("alpha"))
        with self.assertRaises(StoreError):
            store.add([ticket("beta"), ticket("beta")])
        with self.assertRaises(StoreError):
            store.add([ticket("beta"), ticket("Bad Id")])
        self.assertEqual(self.states(store), ["alpha=todo"])
        self.assertEqual(self.states(Store(store.path)), ["alpha=todo"])


class ParseVerdictTests(unittest.TestCase):
    def test_last_block_wins(self) -> None:
        text = ('Thinking.\n```json verdict\n{"action": "drop", "reason": "a"}\n```\nOn reflection:\n'
                '```json verdict\n{"action": "sharpen", "body": "b", "reason": "c"}\n```\n')
        self.assertEqual(parse_verdict(text)["action"], "sharpen")

    def test_no_block(self) -> None:
        self.assertIsNone(parse_verdict("nothing here"))
        self.assertIsNone(parse_verdict('```json\n{"action": "drop"}\n```'))
        self.assertIsNone(parse_verdict(""))

    def test_bad_json_or_not_a_dict(self) -> None:
        self.assertIsNone(parse_verdict("```json verdict\n{not json\n```"))
        self.assertIsNone(parse_verdict("```json verdict\n[1, 2]\n```"))
        good_then_bad = '```json verdict\n{"action": "drop"}\n```\n```json verdict\noops\n```'
        self.assertIsNone(parse_verdict(good_then_bad))


class ReconcileReopenTests(Base):
    def test_reconcile(self) -> None:
        store = self.make(ticket("a"), ticket("b"), ticket("c"))
        store.mark("c", "dropped")
        store.gate_failed("a", ["x"])
        self.assertEqual(store.reconcile({"a": "sha1", "c": "sha3", "ghost": "sha4"}), ["a"])
        a = Store(store.path).get("a")
        self.assertEqual((a["state"], a["commit"], a["last_failure"]), ("done", "sha1", []))
        self.assertEqual(store.get("c")["state"], "dropped")
        self.assertEqual(store.reconcile({"a": "sha1"}), [])

    def test_reopen(self) -> None:
        store = self.make(ticket("a"), ticket("b"))
        store.apply_verdict("a", {"action": "sharpen", "body": "n", "reason": "r"})
        store.gate_failed("a", ["x"])
        self.assertEqual(store.get("a")["state"], "needs-user")
        self.assertEqual(store.reopen(), ["a"])
        a = Store(store.path).get("a")
        self.assertEqual((a["state"], a["round"], a["gate_failures"], a["judged"]), ("todo", 3, 0, False))
        self.assertEqual(store.get("b")["round"], 1)
        self.assertEqual(store.reopen(), [])


if __name__ == "__main__":
    unittest.main()
