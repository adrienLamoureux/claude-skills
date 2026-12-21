"""Ticket store and step-machine transitions (frozen contract C7).

Pure logic, standard library only: no git, no subprocess. The store file is
`<state-dir>/tickets.json`, written atomically (tmp file, then os.replace).

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_store.py
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from fnmatch import fnmatchcase
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

INPUT = ("id", "title", "body", "owns", "test")  # required; "max_lines" optional
DEFAULT_MAX_LINES = 200
DEFAULTS = {"state": "todo", "round": 1, "tier": 0, "gate_failures": 0, "judged": False,
            "last_failure": [], "commit": "", "parent": "", "note": "",
            "trimmed": False,    # the one trim was used; reset by sharpen and reopen
            "kept": "",          # folder under <state>/quarantine with the files of the last failed gate
            "restore": False,    # True: the next gate first puts the kept files back
            "waits_for": "",     # repair ticket id, only in state "wait"
            "repair_for": "",    # outside repair: the blocked ticket's id
            "repairs": [],       # suite repair: the test ids that must turn green
            "pool": "", "worker": "", "model": "",  # who built it last (Store.assign); "" until a pool run sets them
            "first_judged": False,  # the first judge (a worker) gave its one verdict, or was skipped
            "advice": ""}           # the first judge's reason for `drop`: text of another model, for the senior's prompt only
STATES = ("todo", "build", "trim", "gate", "first-judge", "judge", "wait", "split", "done", "dropped", "needs-user")
TERMINAL = ("done", "dropped")
ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
VERDICT_RE = re.compile(r"^```json verdict[ \t]*\r?\n(.*?)^```", re.S | re.M)
MAX_FAILURE_LINES = 40
SPLIT_RANGE = (2, 4)
MAX_FIRST_TRIES = 2  # sessions of the first judge per ticket and round; then the senior judge takes the ticket
MAX_PASSED = 2       # tickets that may stand in `judge` while the others are built
MAX_ADVICE = 1000    # characters of the first judge's advice
GLOB_CHARS = "*?[]{}"
CONTRACT_RULE = ("Schemas, shared types and docs are the contract: never loosen them to make a test pass. "
                 "When test data no longer matches them, the test data is stale and is what must change.")


class StoreError(Exception):
    pass


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_input(t: object, where: str) -> dict:
    """Validate the input keys of one ticket; return a new dict holding only them."""
    if not isinstance(t, dict):
        raise StoreError(f"{where}: ticket is not an object")
    for key in INPUT:
        if key not in t:
            raise StoreError(f"{where}: missing key {key!r}")
    if not isinstance(t["id"], str) or not ID_RE.match(t["id"]):
        raise StoreError(f"{where}: bad id {t['id']!r}")
    where = f"ticket {t['id']}"
    for key in ("title", "body", "test"):
        if not _text(t[key]):
            raise StoreError(f"{where}: {key} must be a non-empty string")
    owns = t["owns"]
    if not isinstance(owns, list) or not owns or not all(_text(o) for o in owns):
        raise StoreError(f"{where}: owns must be a non-empty list of strings")
    max_lines = t.get("max_lines", DEFAULT_MAX_LINES)
    if isinstance(max_lines, bool) or not isinstance(max_lines, int) or max_lines <= 0:
        raise StoreError(f"{where}: max_lines must be a positive integer")
    out = {k: t[k] for k in INPUT}
    out["owns"] = list(owns)
    out["max_lines"] = max_lines
    return out


def _heard(first: bool) -> dict:
    """Which judge was heard: the first judge's verdict leaves `judged` False, so the senior still has its turn."""
    return {"first_judged": True} if first else {"judged": True}


def is_repair(t: dict) -> bool:
    return bool(t.get("repairs") or t.get("repair_for"))


def _read(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text())
    except OSError as e:
        raise StoreError(f"cannot read {path}: {e}") from e
    except ValueError as e:
        raise StoreError(f"invalid JSON in {path}: {e}") from e
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("tickets"), list):
        raise StoreError(f"{path}: expected {{\"version\": 1, \"tickets\": [...]}}")
    return data["tickets"]


def _unique(ids: list[str]) -> None:
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            raise StoreError(f"duplicate ticket id {i!r}")
        seen.add(i)


def _test_prefix(test: str) -> list[str]:
    """The leading words of a test command, up to the first word with '.' or '/'."""
    try:
        words = shlex.split(test)
    except ValueError as e:
        raise StoreError(f"bad test command {test!r}: {e}") from e
    prefix = []
    for w in words:
        if "." in w or "/" in w:
            break
        prefix.append(w)
    return prefix


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.tickets: list[dict] = []
        for i, raw in enumerate(_read(self.path)):
            t = _check_input(raw, f"tickets[{i}]")
            for k, v in DEFAULTS.items():
                t[k] = raw.get(k, list(v) if isinstance(v, list) else v)
            if t["state"] not in STATES:
                raise StoreError(f"ticket {t['id']}: bad state {t['state']!r}")
            self.tickets.append(t)
        _unique([t["id"] for t in self.tickets])

    @classmethod
    def seed(cls, path: Path, source: Path) -> "Store":
        cleaned = [_check_input(t, f"tickets[{i}]") for i, t in enumerate(_read(Path(source)))]
        _unique([t["id"] for t in cleaned])
        if not cleaned:
            raise StoreError(f"{source}: no tickets")
        store = cls.__new__(cls)
        store.path = Path(path)
        store.tickets = [{**t, **{k: list(v) if isinstance(v, list) else v for k, v in DEFAULTS.items()}}
                         for t in cleaned]
        store.save()
        return store

    def add(self, raw: list[dict]) -> list[str]:
        """Append the valid tickets whose id is new, with DEFAULTS; save once; return the ids added."""
        cleaned = [_check_input(t, f"tickets[{i}]") for i, t in enumerate(raw)]
        _unique([t["id"] for t in cleaned])
        known = {t["id"] for t in self.tickets}
        fresh = [t for t in cleaned if t["id"] not in known]
        for t in fresh:
            t.update({k: list(v) if isinstance(v, list) else v for k, v in DEFAULTS.items()})
        self.tickets.extend(fresh)
        if fresh:
            self.save()
        return [t["id"] for t in fresh]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w") as f:
            json.dump({"version": 1, "tickets": self.tickets}, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def get(self, tid: str) -> dict:
        for t in self.tickets:
            if t["id"] == tid:
                return t
        raise StoreError(f"no ticket {tid!r}")

    def _children(self, tid: str) -> list[dict]:
        return [t for t in self.tickets if t["parent"] == tid]

    def current(self, pass_judge: bool = False) -> dict | None:
        """The ticket that stands next. pass_judge: leave out tickets in `judge` that are not repairs."""
        for t in self.tickets:
            if t["state"] == "gate":
                return t
        for t in self.tickets:
            if t["state"] == "split":
                kids = self._children(t["id"])
                if kids and all(k["state"] in TERMINAL for k in kids):
                    t["state"] = "gate"
                    self.save()
                    return t
        for t in self.tickets:
            if t["state"] == "wait":
                repair = next((r for r in self.tickets if r["id"] == t["waits_for"]), None)
                if repair is not None and repair["state"] == "done":
                    t.update(state="gate", restore=True, waits_for="")
                    self.save()
                    return t
                if repair is None or repair["state"] == "dropped":
                    t["state"], t["note"] = "needs-user", f"its repair {t['waits_for']} was dropped"
                    self.save()
                    return self.current(pass_judge)
        for t in self.tickets:
            if t["state"] == "judge" and pass_judge and not is_repair(t):
                continue
            if t["state"] in ("todo", "build", "trim", "first-judge", "judge"):
                return t
        return None

    def by_commit(self, sha: str) -> dict | None:
        if not sha:
            return None
        for t in self.tickets:
            c = t["commit"]
            if c and (c.startswith(sha) or sha.startswith(c)):
                return t
        return None

    def open_repairs(self) -> set[str]:
        return {i for t in self.tickets if t["state"] not in TERMINAL for i in t["repairs"]}

    def repair_tries(self) -> dict[str, int]:
        tries: dict[str, int] = {}
        for t in self.tickets:
            for i in set(t["repairs"]):
                tries[i] = tries.get(i, 0) + 1
        return tries

    def assign(self, tid: str, pool: str, worker: str, model: str) -> None:
        """Who builds the ticket now: the three labels change together, in one save, before the session starts."""
        t = self.get(tid)
        t["pool"], t["worker"], t["model"] = pool, worker, model
        self.save()

    def keep(self, tid: str, kept: str) -> None:
        t = self.get(tid)
        t["kept"], t["restore"] = kept, True
        self.save()

    def rebuild(self, tid: str) -> None:
        """Kept work is unusable: build again. Not a failure; an open repair it waited for is dropped."""
        t = self.get(tid)
        for r in self.tickets:
            if t["waits_for"] and r["id"] == t["waits_for"] and r["state"] not in TERMINAL:
                r["state"], r["note"] = "dropped", "the blocked ticket is built again"
        t.update(state="todo", kept="", restore=False, waits_for="")
        t["round"] += 1
        self.save()

    def reject_verdict(self, tid: str, reason: str) -> None:
        t = self.get(tid)
        if t["state"] == "first-judge":  # the reason may quote a worker: no note, the next try is the last
            return
        t["note"] = f"verdict rejected: {reason}"
        self.save()

    def skip_first_judge(self, tid: str) -> None:
        """No first opinion (no pool, the same model, or two bad tries): the senior judge takes the ticket."""
        t = self.get(tid)
        if t["state"] == "first-judge":
            t["state"], t["first_judged"] = "judge", True
            self.save()

    def _new_repair(self, *, title: str, body: str, owns: list[str], test: str, repairs: object,
                    repair_for: str, taken: frozenset[str]) -> dict:
        used = {t["id"] for t in self.tickets} | set(taken)
        n = 1
        while f"repair-{n}" in used:
            n += 1
        r = _check_input({"id": f"repair-{n}", "title": title, "body": body, "owns": owns, "test": test,
                          "max_lines": DEFAULT_MAX_LINES}, "repair")
        r.update({k: list(v) if isinstance(v, list) else v for k, v in DEFAULTS.items()})
        r.update(repairs=[str(i) for i in repairs], repair_for=repair_for)
        at = next((i for i, t in enumerate(self.tickets)
                   if t["state"] in ("todo", "build", "trim", "first-judge", "judge", "wait")), len(self.tickets))
        self.tickets.insert(at, r)
        return r

    def add_repair(self, *, title: str, body: str, owns: list[str], test: str, repairs: object = (),
                   repair_for: str = "", taken: frozenset[str] = frozenset()) -> str:
        r = self._new_repair(title=title, body=body, owns=owns, test=test, repairs=repairs,
                             repair_for=repair_for, taken=taken)
        self.save()
        return r["id"]

    def blocked(self) -> list[dict]:
        return [t for t in self.tickets if t["state"] == "needs-user"]

    def mark(self, tid: str, state: str, note: str = "") -> None:
        if state not in STATES:
            raise StoreError(f"bad state {state!r}")
        t = self.get(tid)
        t["state"] = state
        if note:
            t["note"] = note
        self.save()

    def gate_passed(self, tid: str, commit: str) -> None:
        t = self.get(tid)
        t["state"], t["commit"], t["last_failure"] = "done", commit, []
        self.save()

    def gate_failed(self, tid: str, lines: list[str], *, only_size: bool = False, first_judge: bool = False) -> str:
        t = self.get(tid)
        t["last_failure"] = [str(x) for x in lines[:MAX_FAILURE_LINES]]
        t["restore"] = False
        if only_size and not t["trimmed"] and not t["repair_for"]:
            t["state"], t["trimmed"] = "trim", True
            t["round"] += 1
            self.save()
            return "trim"
        t["gate_failures"] += 1
        t["tier"] += 1
        if t["judged"]:
            if t["repair_for"]:
                t["state"], t["note"] = "dropped", "failed the gate after the judge"
            else:
                t["state"], t["note"] = "needs-user", "failed the gate after the judge"
        elif t["first_judged"]:  # the first judge was heard (or skipped): the next failure goes to the senior at once
            t["state"] = "judge"
        elif t["gate_failures"] >= 2:
            t["state"] = "first-judge" if first_judge else "judge"
        else:
            t["state"] = "todo"
            t["round"] += 1
        self.save()
        return t["state"]

    def apply_verdict(self, tid: str, verdict: dict, taken: frozenset[str] = frozenset()) -> str:
        """The state tells who judged. The first judge (a worker) never drops a ticket: `drop` hands it to the
        senior judge with its reason as `advice`; sharpen, split and outside mark `first_judged`, not `judged`."""
        t = self.get(tid)
        action = verdict.get("action") if isinstance(verdict, dict) else None
        first = t["state"] == "first-judge"
        if action == "sharpen":
            return self._sharpen(t, verdict, first)
        if action == "split":
            return self._split(t, verdict, first)
        if action == "outside":
            return self._outside(t, verdict, taken, first)
        if action == "drop":
            if first:
                t["state"], t["first_judged"] = "judge", True
                t["advice"] = " ".join(str(verdict.get("reason") or "").replace("`", "'").split())[:MAX_ADVICE]
                self.save()
                return "judge"
            t["state"], t["note"], t["advice"] = "dropped", str(verdict.get("reason", "")), ""
            self.save()
            return "dropped"
        raise StoreError(f"unknown verdict action {action!r}")

    def _outside(self, t: dict, v: dict, taken: frozenset[str], first: bool = False) -> str:
        if is_repair(t):
            raise StoreError("outside: a repair ticket may only be sharpened or dropped")
        for key in ("file", "change", "reason"):
            if not _text(v.get(key)):
                raise StoreError(f"outside: {key} must be a non-empty string")
        f = v["file"].strip()
        while f.startswith("./"):
            f = f[2:]
        if not f or f.startswith("/") or ".." in f.split("/"):
            raise StoreError(f"outside: bad file {v['file']!r}")
        if any(c in f for c in GLOB_CHARS):
            raise StoreError("outside: file must be one literal path, no glob")
        if any(fnmatchcase(f, o) for o in t["owns"]):
            raise StoreError(f"outside: {f} is owned by this ticket")
        if not t["kept"]:
            raise StoreError("outside: no kept work to gate again")
        body = "\n\n".join([v["reason"].strip(), f"Change {f}: {v['change'].strip()}",
                            "The blocked ticket's files are already in the working tree for the test; "
                            "do not edit them.", CONTRACT_RULE])
        r = self._new_repair(title=f"Repair {f} for {t['id']}", body=body, owns=[f], test=t["test"],
                             repairs=(), repair_for=t["id"], taken=taken)
        t.update(state="wait", gate_failures=0, waits_for=r["id"], advice="", **_heard(first))
        t["round"] += 1
        self.save()
        return "wait"

    def _sharpen(self, t: dict, v: dict, first: bool = False) -> str:
        if not _text(v.get("body")):
            raise StoreError("sharpen: body must be a non-empty string")
        if "title" in v and not _text(v["title"]):
            raise StoreError("sharpen: title must be a non-empty string")
        t["body"] = v["body"]
        if "title" in v:
            t["title"] = v["title"]
        t.update(state="todo", gate_failures=0, last_failure=[], trimmed=False, note="", advice="", **_heard(first))
        t["round"] += 1
        self.save()
        return "todo"

    def _split(self, t: dict, v: dict, first: bool = False) -> str:
        if is_repair(t):
            raise StoreError("split: a repair ticket may only be sharpened or dropped")
        kids = v.get("tickets")
        lo, hi = SPLIT_RANGE
        if not isinstance(kids, list) or not lo <= len(kids) <= hi:
            raise StoreError(f"split: needs {lo}-{hi} tickets")
        taken = {x["id"] for x in self.tickets}
        prefix = _test_prefix(t["test"])
        made = []
        for k in kids:
            if not isinstance(k, dict):
                raise StoreError("split: child is not an object")
            if not isinstance(k.get("id"), str):
                raise StoreError(f"split: bad id {k.get('id')!r}")
            if k.get("id") in taken:
                raise StoreError(f"split: id {k.get('id')!r} already used")
            test = k.get("test", t["test"])
            if not _text(test) or _test_prefix(test)[:len(prefix)] != prefix:
                raise StoreError(f"split: test of {k.get('id')!r} must start with {' '.join(prefix)!r}")
            child = _check_input({"id": k.get("id"), "title": k.get("title"), "body": k.get("body"),
                                  "owns": k.get("owns"), "test": test, "max_lines": t["max_lines"]},
                                 "split child")
            if not set(child["owns"]) <= set(t["owns"]):
                raise StoreError(f"split: owns of {child['id']!r} must be a subset of {t['owns']}")
            taken.add(child["id"])
            child.update({kk: list(vv) if isinstance(vv, list) else vv for kk, vv in DEFAULTS.items()})
            child.update(tier=t["tier"], parent=t["id"], **_heard(first))
            made.append(child)
        at = self.tickets.index(t) + 1
        self.tickets[at:at] = made
        t.update(state="split", advice="", **_heard(first))
        self.save()
        return "split"

    def reconcile(self, done: dict[str, str]) -> list[str]:
        marked = []
        for t in self.tickets:
            if t["id"] in done and t["state"] not in TERMINAL:
                t["state"], t["commit"], t["last_failure"] = "done", done[t["id"]], []
                marked.append(t["id"])
        if marked:
            self.save()
        return marked

    def reopen(self) -> list[str]:
        opened = []
        for t in self.tickets:
            if t["state"] == "needs-user":
                t.update(state="todo", gate_failures=0, judged=False, first_judged=False, advice="", trimmed=False,
                         restore=False, waits_for="", note="")
                t["round"] += 1
                opened.append(t["id"])
        if opened:
            self.save()
        return opened


def parse_verdict(text: str) -> dict | None:
    """The last json-verdict block in text, if it holds a JSON object."""
    blocks = VERDICT_RE.findall(text or "")
    if not blocks:
        return None
    try:
        verdict = json.loads(blocks[-1])
    except ValueError:
        return None
    return verdict if isinstance(verdict, dict) else None
