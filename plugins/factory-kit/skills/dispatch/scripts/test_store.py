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

from store import CONTRACT_RULE, DEFAULTS, Store, StoreError, parse_verdict  # noqa: E402
from store import MAX_ADVICE, MAX_PASSED  # noqa: E402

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


class LadderTests(Base):
    def outside(self, **over) -> dict:
        v = {"action": "outside", "file": "web/Studio.test.tsx", "change": "use the new shape", "reason": "stale"}
        v.update(over)
        return v

    def blocked(self, *extra: dict) -> Store:
        """alpha failed twice, was judged and kept its files; ready for an outside verdict."""
        store = self.make(ticket("alpha"), *extra)
        store.gate_failed("alpha", ["x"])
        store.gate_failed("alpha", ["y"])
        store.keep("alpha", "q-1")
        return store

    def waiting(self) -> Store:
        store = self.blocked()
        store.apply_verdict("alpha", self.outside())
        return store

    def test_only_size_goes_to_trim_once(self) -> None:
        store = self.make()
        store.keep("alpha", "q-1")
        self.assertEqual(store.gate_failed("alpha", ["size"], only_size=True), "trim")
        t = store.get("alpha")
        self.assertEqual((t["trimmed"], t["restore"], t["round"], t["last_failure"]), (True, False, 2, ["size"]))
        self.assertEqual(store.current()["id"], "alpha")
        self.assertEqual(store.gate_failed("alpha", ["size"], only_size=True), "todo")
        self.assertEqual((t["gate_failures"], t["tier"]), (1, 1))
        store.apply_verdict("alpha", {"action": "sharpen", "body": "n", "reason": "r"})
        self.assertEqual((t["trimmed"], t["note"]), (False, ""))
        self.assertEqual(store.gate_failed("alpha", ["size"], only_size=True), "trim")

    def test_trim_not_counted_as_failure(self) -> None:
        store = self.make()
        store.gate_failed("alpha", ["size"], only_size=True)
        t = Store(store.path).get("alpha")
        self.assertEqual((t["state"], t["gate_failures"], t["tier"], t["judged"]), ("trim", 0, 0, False))

    def test_outside_creates_repair_and_waits(self) -> None:
        store = self.blocked(ticket("z"))
        self.assertEqual(store.apply_verdict("alpha", self.outside(file="./web/Studio.test.tsx")), "wait")
        a, r = store.get("alpha"), store.get("repair-1")
        self.assertEqual((a["state"], a["judged"], a["gate_failures"], a["waits_for"], a["round"]),
                         ("wait", True, 0, "repair-1", 3))
        self.assertEqual((r["title"], r["owns"], r["test"], r["repair_for"], r["state"], r["max_lines"]),
                         ("Repair web/Studio.test.tsx for alpha", ["web/Studio.test.tsx"], TEST, "alpha", "todo", 200))
        for part in ("stale", "Change web/Studio.test.tsx: use the new shape", "do not edit them.", CONTRACT_RULE):
            self.assertIn(part, r["body"])
        self.assertEqual(self.states(store), ["repair-1=todo", "alpha=wait", "z=todo"])
        self.assertEqual(Store(store.path).tickets, store.tickets)
        self.assertEqual(store.current()["id"], "repair-1")

    def test_wait_ticket_gated_after_repair_done(self) -> None:
        store = self.waiting()
        store.gate_passed("repair-1", "abc")
        a = store.current()
        self.assertEqual((a["id"], a["state"], a["restore"], a["waits_for"], a["kept"]), ("alpha", "gate", True, "", "q-1"))
        self.assertEqual(Store(store.path).get("alpha")["state"], "gate")

    def test_wait_ticket_needs_user_when_repair_dropped(self) -> None:
        for how in ("dropped", "missing"):
            store = self.waiting()
            if how == "dropped":
                store.mark("repair-1", "dropped")
            else:
                store.tickets = [t for t in store.tickets if t["id"] != "repair-1"]
            self.assertIsNone(store.current(), how)
            a = store.get("alpha")
            self.assertEqual((a["state"], a["note"]), ("needs-user", "its repair repair-1 was dropped"), how)

    def test_failed_outside_repair_is_dropped(self) -> None:
        store = self.waiting()
        self.assertEqual(store.gate_failed("repair-1", ["x"]), "todo")
        self.assertEqual(store.gate_failed("repair-1", ["x"]), "judge")
        store.apply_verdict("repair-1", {"action": "sharpen", "body": "n", "reason": "r"})
        self.assertEqual(store.gate_failed("repair-1", ["x"]), "dropped")
        self.assertIsNone(store.current())
        self.assertEqual(store.get("alpha")["note"], "its repair repair-1 was dropped")
        self.assertEqual(store.gate_failed("repair-1", ["x"], only_size=True), "dropped")
        self.assertEqual(store.get("repair-1")["trimmed"], False)

    def test_repair_ticket_cannot_ask_outside_or_split(self) -> None:
        store = self.waiting()
        store.add_repair(title="T", body="B", owns=["pkg/a.py"], test=TEST, repairs=["t1"])
        for tid in ("repair-1", "repair-2"):
            store.get(tid)["kept"] = "q-9"
            before = json.dumps(store.tickets)
            for v in (self.outside(), {"action": "split", "reason": "r", "tickets": [
                    {"id": "s1", "title": "t", "body": "b", "owns": ["web/Studio.test.tsx"]},
                    {"id": "s2", "title": "t", "body": "b", "owns": ["web/Studio.test.tsx"]}]}):
                with self.assertRaises(StoreError):
                    store.apply_verdict(tid, v)
            self.assertEqual(json.dumps(store.tickets), before)

    def test_outside_rejections_leave_store_unchanged(self) -> None:
        store = self.blocked()
        before = json.dumps(store.tickets)
        bad = {"owned file": self.outside(file="pkg/a.py"), "owned by glob": self.outside(file="pkg/b.py"),
               "glob": self.outside(file="web/*.test.tsx"), "empty file": self.outside(file="./"),
               "empty change": self.outside(change=" "), "empty reason": self.outside(reason=""),
               "no file": {"action": "outside", "change": "c", "reason": "r"},
               "int file": self.outside(file=3), "parent dir": self.outside(file="../x.py")}
        for name, v in bad.items():
            with self.subTest(name), self.assertRaises(StoreError):
                store.apply_verdict("alpha", v)
            self.assertEqual(json.dumps(store.tickets), before, name)
        store.get("alpha")["kept"] = ""
        before = json.dumps(store.tickets)
        with self.assertRaises(StoreError):
            store.apply_verdict("alpha", self.outside())
        self.assertEqual(json.dumps(store.tickets), before)

    def test_rebuild_drops_the_open_repair(self) -> None:
        store = self.waiting()
        store.rebuild("alpha")
        a = Store(store.path).get("alpha")
        self.assertEqual((a["state"], a["kept"], a["restore"], a["waits_for"], a["round"], a["gate_failures"]),
                         ("todo", "", False, "", 4, 0))
        r = store.get("repair-1")
        self.assertEqual((r["state"], r["note"]), ("dropped", "the blocked ticket is built again"))
        store.mark("alpha", "trim")
        store.keep("alpha", "q-2")
        store.rebuild("alpha")
        self.assertEqual((store.get("alpha")["state"], store.get("alpha")["tier"]), ("todo", 2))

    def test_split_parent_failing_again_needs_user(self) -> None:
        store = self.make()
        store.apply_verdict("alpha", {"action": "split", "reason": "r", "tickets": [
            {"id": "a1", "title": "t", "body": "b", "owns": ["pkg/a.py"]},
            {"id": "a2", "title": "t", "body": "b", "owns": ["pkg/b.py"]}]})
        self.assertTrue(store.get("alpha")["judged"])
        store.mark("a1", "done")
        store.mark("a2", "done")
        self.assertEqual(store.current()["id"], "alpha")
        self.assertEqual(store.gate_failed("alpha", ["x"]), "needs-user")

    def test_repair_id_skips_taken(self) -> None:
        store = self.make(ticket("repair-1"))
        self.assertEqual(store.add_repair(title="T", body="B", owns=["a.py"], test=TEST, taken=frozenset({"repair-2"})),
                         "repair-3")
        self.assertEqual(store.add_repair(title="T", body="B", owns=["a.py"], test=TEST), "repair-2")
        with self.assertRaises(StoreError):
            store.add_repair(title="", body="B", owns=["a.py"], test=TEST)
        self.assertEqual(len(store.tickets), 3)

    def test_repair_tries_counts_all_states(self) -> None:
        store = self.make(ticket("a"), ticket("b"))
        store.mark("a", "done")
        r1 = store.add_repair(title="T", body="B", owns=["a.py"], test=TEST, repairs=["t1", "t2"])
        r2 = store.add_repair(title="T", body="B", owns=["a.py"], test=TEST, repairs=["t1"])
        self.assertEqual(store.open_repairs(), {"t1", "t2"})
        store.mark(r1, "dropped")
        store.mark(r2, "done")
        self.assertEqual(store.open_repairs(), set())
        self.assertEqual(store.repair_tries(), {"t1": 2, "t2": 1})
        self.assertEqual(self.states(store), ["a=done", "repair-2=done", "repair-1=dropped", "b=todo"])

    def test_by_commit(self) -> None:
        store = self.make(ticket("a"), ticket("b"))
        store.gate_passed("b", "abcdef1234")
        self.assertEqual(store.by_commit("abcdef1")["id"], "b")
        self.assertEqual(store.by_commit("abcdef1234")["id"], "b")
        self.assertIsNone(store.by_commit("ffffff"))
        self.assertIsNone(store.by_commit(""))

    def test_old_file_without_new_keys_loads(self) -> None:
        old = {k: v for k, v in DEFAULTS.items() if k in ("state", "round", "tier", "gate_failures", "judged",
                                                          "last_failure", "commit", "parent", "note")}
        path = self.dir / "old.json"
        path.write_text(json.dumps({"version": 1, "tickets": [{**ticket(), **old, "state": "judge"}]}))
        t = Store(path).get("alpha")
        self.assertEqual(t["state"], "judge")
        for k in ("trimmed", "kept", "restore", "waits_for", "repair_for", "repairs"):
            self.assertEqual(t[k], DEFAULTS[k])
        t["repairs"].append("x")
        self.assertEqual(DEFAULTS["repairs"], [])

    def test_reopen_resets_the_ladder_keys(self) -> None:
        store = self.waiting()
        store.mark("alpha", "needs-user", "its repair repair-1 was dropped")
        store.get("alpha").update(trimmed=True, restore=True, waits_for="repair-1")
        self.assertEqual(store.reopen(), ["alpha"])
        a = store.get("alpha")
        self.assertEqual((a["trimmed"], a["restore"], a["waits_for"], a["note"]), (False, False, "", ""))

    def test_reject_verdict_and_keep(self) -> None:
        store = self.make()
        store.keep("alpha", "q-1")
        store.reject_verdict("alpha", "file is owned")
        a = Store(store.path).get("alpha")
        self.assertEqual((a["note"], a["kept"], a["restore"]), ("verdict rejected: file is owned", "q-1", True))


class FirstJudgeTests(Base):
    """The first judge (a worker) gives one opinion; the senior judge keeps its turn (frozen contract B6)."""

    SHARPEN = {"action": "sharpen", "body": "Clearer.", "reason": "r"}

    def at_first_judge(self, *extra: dict) -> Store:
        store = self.make(ticket("alpha"), *extra)
        self.assertEqual(store.gate_failed("alpha", ["x"], first_judge=True), "todo")
        self.assertEqual(store.gate_failed("alpha", ["y"], first_judge=True), "first-judge")
        return store

    def test_ladder_order(self) -> None:
        store = self.at_first_judge()
        a = store.get("alpha")
        self.assertEqual(store.current()["id"], "alpha")
        self.assertEqual(store.apply_verdict("alpha", self.SHARPEN), "todo")
        self.assertEqual((a["first_judged"], a["judged"], a["gate_failures"], a["round"]), (True, False, 0, 3))
        self.assertEqual(store.gate_failed("alpha", ["z"], first_judge=True), "judge")  # at once, no second retry
        self.assertEqual(store.apply_verdict("alpha", self.SHARPEN), "todo")
        self.assertEqual((a["first_judged"], a["judged"]), (True, True))
        self.assertEqual(store.gate_failed("alpha", ["w"], first_judge=True), "needs-user")

    def test_no_first_judge_is_the_060_ladder(self) -> None:
        store = self.make()
        self.assertEqual([store.gate_failed("alpha", ["x"]), store.gate_failed("alpha", ["x"])], ["todo", "judge"])
        store.apply_verdict("alpha", self.SHARPEN)
        a = store.get("alpha")
        self.assertEqual((a["judged"], a["first_judged"], a["advice"]), (True, False, ""))
        self.assertEqual(store.gate_failed("alpha", ["x"]), "needs-user")

    def test_drop_by_the_first_judge_goes_to_the_senior(self) -> None:
        store = self.at_first_judge()
        a = store.get("alpha")
        self.assertEqual(store.apply_verdict("alpha", {"action": "drop", "reason": "not  worth\nit `x`"}), "judge")
        self.assertEqual((a["state"], a["first_judged"], a["judged"], a["note"]), ("judge", True, False, ""))
        self.assertEqual(a["advice"], "not worth it 'x'")
        self.assertEqual(store.apply_verdict("alpha", {"action": "drop", "reason": "agreed"}), "dropped")
        self.assertEqual((a["state"], a["note"], a["advice"]), ("dropped", "agreed", ""))

    def test_advice_is_short_and_never_a_note(self) -> None:
        store = self.at_first_judge()
        store.apply_verdict("alpha", {"action": "drop", "reason": "w" * 5000})
        a = store.get("alpha")
        self.assertEqual((len(a["advice"]), a["note"]), (MAX_ADVICE, ""))
        store.reject_verdict("alpha", "no verdict block")  # a senior's rejection is a note; advice stays for the next try
        self.assertEqual((a["note"], len(a["advice"])), ("verdict rejected: no verdict block", MAX_ADVICE))

    def test_a_rejected_first_verdict_writes_no_note(self) -> None:
        store = self.at_first_judge()
        store.reject_verdict("alpha", "outside: bad file 'WORKER TEXT'")
        a = Store(store.path).get("alpha")
        self.assertEqual((a["state"], a["note"], a["advice"]), ("first-judge", "", ""))

    def test_skip_first_judge_only_moves_that_state(self) -> None:
        store = self.at_first_judge()
        store.skip_first_judge("alpha")
        a = Store(store.path).get("alpha")
        self.assertEqual((a["state"], a["first_judged"], a["judged"], a["advice"]), ("judge", True, False, ""))
        store.skip_first_judge("alpha")  # not in first-judge: nothing happens
        self.assertEqual(a["state"], "judge")

    def test_split_by_the_first_judge_sends_the_next_failure_to_the_senior(self) -> None:
        store = self.at_first_judge()
        kids = [{"id": f"alpha-{n}", "title": "t", "body": "b", "owns": ["pkg/a.py"]} for n in (1, 2)]
        self.assertEqual(store.apply_verdict("alpha", {"action": "split", "tickets": kids, "reason": "r"}), "split")
        a, k = store.get("alpha"), store.get("alpha-1")
        self.assertEqual((a["first_judged"], a["judged"], k["first_judged"], k["judged"]), (True, False, True, False))
        self.assertEqual(store.gate_failed("alpha-1", ["x"], first_judge=True), "judge")  # not a first judge again
        store.mark("alpha-1", "done")
        store.mark("alpha-2", "done")
        self.assertEqual(store.current()["id"], "alpha")
        self.assertEqual(store.gate_failed("alpha", ["x"], first_judge=True), "judge")

    def test_split_by_the_senior_is_as_before(self) -> None:
        store = self.make()
        store.gate_failed("alpha", ["x"])
        store.gate_failed("alpha", ["x"])
        kids = [{"id": f"alpha-{n}", "title": "t", "body": "b", "owns": ["pkg/a.py"]} for n in (1, 2)]
        store.apply_verdict("alpha", {"action": "split", "tickets": kids, "reason": "r"})
        self.assertEqual([(t["judged"], t["first_judged"]) for t in store.tickets], [(True, False)] * 3)

    def test_outside_by_the_first_judge_leaves_the_senior_its_turn(self) -> None:
        store = self.at_first_judge()
        store.keep("alpha", "q-1")
        v = {"action": "outside", "file": "web/Studio.test.tsx", "change": "c", "reason": "stale"}
        self.assertEqual(store.apply_verdict("alpha", v), "wait")
        a = store.get("alpha")
        self.assertEqual((a["state"], a["first_judged"], a["judged"], a["gate_failures"]), ("wait", True, False, 0))
        self.assertEqual(store.get("repair-1")["repair_for"], "alpha")
        self.assertEqual(store.tickets[0]["id"], "repair-1")  # the repair stands before the blocked ticket, as for the senior
        store.mark("repair-1", "done")
        self.assertEqual(store.current()["id"], "alpha")
        self.assertEqual(store.gate_failed("alpha", ["x"], first_judge=True), "judge")

    def test_a_repair_can_only_be_sharpened_by_the_first_judge_too(self) -> None:
        store = self.at_first_judge()
        store.keep("alpha", "q-1")
        store.apply_verdict("alpha", {"action": "outside", "file": "web/S.test.tsx", "change": "c", "reason": "r"})
        for n in (1, 2):
            store.gate_failed("repair-1", ["x"], first_judge=True)
        self.assertEqual(store.get("repair-1")["state"], "first-judge")
        with self.assertRaises(StoreError):
            store.apply_verdict("repair-1", {"action": "outside", "file": "x.py", "change": "c", "reason": "r"})
        self.assertEqual(store.get("repair-1")["state"], "first-judge")

    def test_current_passes_over_a_waiting_judge_but_not_a_repair(self) -> None:
        store = self.make(ticket("a1"), ticket("b1"), ticket("r1"))
        store.get("r1")["repair_for"] = "zz"
        store.mark("a1", "judge")
        self.assertEqual(store.current()["id"], "a1")
        self.assertEqual(store.current(pass_judge=True)["id"], "b1")
        store.mark("b1", "done")
        self.assertEqual(store.current(pass_judge=True)["id"], "r1")
        store.mark("r1", "judge")
        self.assertEqual(store.current(pass_judge=True)["id"], "r1")  # a repair is never passed over
        store.mark("r1", "done")
        self.assertIsNone(store.current(pass_judge=True))
        self.assertEqual(store.current()["id"], "a1")
        self.assertEqual(MAX_PASSED, 2)

    def test_a_ticket_at_the_first_judge_is_not_passed_over(self) -> None:
        store = self.make(ticket("a1"), ticket("b1"))
        store.mark("a1", "first-judge")
        self.assertEqual(store.current(pass_judge=True)["id"], "a1")

    def test_reopen_clears_the_first_judge_keys(self) -> None:
        store = self.at_first_judge()
        store.apply_verdict("alpha", {"action": "drop", "reason": "r"})
        store.get("alpha")["first_judged"] = True
        store.mark("alpha", "needs-user", "x")
        self.assertEqual(store.reopen(), ["alpha"])
        a = store.get("alpha")
        self.assertEqual((a["first_judged"], a["advice"], a["judged"]), (False, "", False))

    def test_old_file_without_the_keys_loads(self) -> None:
        path = self.dir / "old.json"
        path.write_text(json.dumps({"version": 1, "tickets": [{**ticket(), "state": "judge", "judged": False}]}))
        a = Store(path).get("alpha")
        self.assertEqual((a["first_judged"], a["advice"]), (False, ""))


if __name__ == "__main__":
    unittest.main()
