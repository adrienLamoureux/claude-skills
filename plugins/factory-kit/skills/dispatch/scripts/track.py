"""Read-only tracker for a factory-kit run and its launchd agent (stdlib only).

  python3 -I track.py summary <repo> [--label L]
  python3 -I track.py wait <repo> [--label L] [--interval 30] [--stall-s 900]
  python3 -I track.py report <repo> [--json] [--last 10]

`wait` blocks until something notable happens, prints one line per event, appends them with a
UTC time to <repo>.logs/timeline.md, saves its cursor to <repo>.logs/track.json and exits 0.
Exit 3: the run is done and the launchd agent is gone, so there is nothing left to track.
Exit 2: no .factory in the repo.
`report` prints usage, progress and the last operations (--json: the machine form, see report.py);
it writes nothing, creates no .logs folder and never calls launchctl.
--label defaults to com.factory-kit.<slug> from .factory/state.json; without a slug there are
no launchd checks. It writes only under <repo>.logs and never signals any process.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import report  # noqa: E402
from launchd_common import agent_info, label_for, logs_dir, read_state  # noqa: E402

TERMINAL = "done"


def _json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def _jsonl(path: Path) -> list[dict]:
    out = []
    for line in _lines(path):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _dicts(items) -> list[dict]:
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _milestones(fdir: Path) -> list[dict]:
    data = _json(fdir / "milestones.json", {})
    return [m for m in _dicts(data.get("milestones", []) if isinstance(data, dict) else [])
            if "id" in m]


def _tickets(fdir: Path) -> list[dict]:
    store = _json(fdir / "tickets.json", {})
    return _dicts(store.get("tickets", []) if isinstance(store, dict) else store)


def snapshot(repo: Path, label: str | None) -> dict:
    fdir = repo / ".factory"
    state = read_state(repo)
    step = state.get("step")
    return {
        "status": state.get("status", "absent"),
        "message": state.get("message", ""),
        "step": step.get("key") if isinstance(step, dict) else None,
        "last_beat": state.get("last_beat") or 0,
        "milestones": {str(m["id"]): m.get("state", "unknown") for m in _milestones(fdir)},
        "notify": len(_lines(fdir / "notify.log")),
        "verify": len(_lines(fdir / "verify.jsonl")),
        "suite": len(_lines(fdir / "suite.jsonl")),
        "launchd": agent_info(label) if label else {},
    }


def milestone_digest(repo: Path, mid: str) -> str:
    fdir = repo / ".factory"
    ms = {str(m["id"]): m for m in _milestones(fdir)}
    ids = {t.get("id") if isinstance(t, dict) else t for t in ms.get(mid, {}).get("tickets", [])}
    tickets = [t for t in _tickets(fdir) if t.get("id") in ids]
    runs = [r for r in _jsonl(fdir / "runs.jsonl") if r.get("ticket") in ids or r.get("ticket") == mid]
    cost = sum(r.get("cost_usd") or 0 for r in runs)
    retried = sum(1 for t in tickets if (t.get("tier") or 0) >= 1)
    judged = sum(1 for t in tickets if t.get("judged"))
    dropped = sum(1 for t in tickets if t.get("state") == "dropped")
    text = (f"{len(tickets)} tickets, {retried} retried, {judged} judged, {dropped} dropped; "
            f"{len(runs)} sessions, USD {cost:.2f}")
    per = {}
    for r in runs:
        if isinstance(r.get("backend"), str) and r["backend"]:
            per[r["backend"]] = per.get(r["backend"], 0) + 1
    return text + ("; " + ", ".join(f"{b} {n}" for b, n in sorted(per.items())) if len(per) > 1 else "")


def _launchd_events(lo: dict, ln: dict) -> list[str]:
    out = []
    if not (lo and ln):
        return out
    if lo.get("loaded") and not ln.get("loaded"):
        out.append("launchd: agent unloaded" + (", plist removed" if lo.get("plist") and not ln.get("plist") else ""))
    elif not lo.get("loaded") and ln.get("loaded"):
        out.append("launchd: agent loaded")
    elif ln.get("loaded"):
        if lo.get("plist") and not ln.get("plist"):
            out.append("launchd: plist removed")
        if ln.get("runs", 0) > lo.get("runs", 0):
            out.append(f"launchd: started the job again (run {ln['runs']}, last exit {ln.get('last_exit')})")
    return out


def events(repo: Path, old: dict, new: dict, stall_s: float, now: float) -> list[str]:
    fdir = repo / ".factory"
    out = []
    stalled = new["status"] == "running" and now - (new["last_beat"] or now) > stall_s
    new["stall_seen"] = stalled
    if not old:
        new["stall_told"] = False
        done = [m for m, s in new["milestones"].items() if s == "done"]
        out.append(f"tracking started: {new['status']}, {len(done)} of {len(new['milestones'])} "
                   f"milestones done, step {new['step'] or 'none'}")
        return out
    # A log that got shorter was rotated or rewritten: read it again from its start.
    n0 = old.get("notify", 0) if old.get("notify", 0) <= new["notify"] else 0
    v0 = old.get("verify", 0) if old.get("verify", 0) <= new["verify"] else 0
    # An old cursor without "suite" starts at the current count.
    s0 = old.get("suite", new["suite"])
    s0 = s0 if s0 <= new["suite"] else 0
    for line in _lines(fdir / "notify.log")[n0:new["notify"]]:
        out.append(f"alert: {line.split(': ', 1)[-1]}")
    for v in _jsonl(fdir / "verify.jsonl")[v0:new["verify"]]:
        failed = ", ".join(str(x) for x in v.get("failed") or []) or "none"
        out.append(f"verify {v.get('milestone')}: {'pass' if v.get('ok') else 'fail'}, "
                   f"{v.get('passed')} passed, failed: {failed}")
    for rec in _jsonl(fdir / "suite.jsonl")[s0:new["suite"]]:
        if rec.get("repair"):
            n = rec.get("red")
            out.append(f"suite: {n if isinstance(n, int) else 0} tests red after {rec.get('after') or 'start'}, "
                       f"{rec['repair']} added")
    for mid, st in new["milestones"].items():
        was = (old.get("milestones") or {}).get(mid) or "none"
        if was != st:
            line = f"{mid}: {was} -> {st}"
            if st == "done":
                line += f" ({milestone_digest(repo, mid)})"
            out.append(line)
    if new["status"] != old["status"]:
        out.append(f"status: {old['status']} -> {new['status']}: {new['message']}")
    # A stall counts only when seen on two checks in a row (a waking Mac is not one), told once.
    new["stall_told"] = bool(old.get("stall_told")) if stalled else False
    if stalled and old.get("stall_seen") and not new["stall_told"]:
        out.append(f"stalled: no heartbeat for {int((now - new['last_beat']) / 60)} min "
                   f"(Mac asleep, or the dispatcher died), step {new['step'] or 'none'}")
        new["stall_told"] = True
    out.extend(_launchd_events(old.get("launchd") or {}, new.get("launchd") or {}))
    return out


def run_ended(snap: dict, label: str | None) -> bool:
    """True when the run is done and no launchd agent is left to restart or report on."""
    return snap["status"] == TERMINAL and (not label or not snap["launchd"].get("loaded"))


def _write_events(repo: Path, found: list[str], new: dict, now: float) -> None:
    logs = logs_dir(repo)
    logs.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(now))
    with open(logs / "timeline.md", "a", encoding="utf-8") as fh:
        fh.writelines(f"- {stamp} {e}\n" for e in found)
    tmp = logs / "track.json.tmp"
    tmp.write_text(json.dumps(new), encoding="utf-8")
    os.replace(tmp, logs / "track.json")


def wait(repo: Path, label: str | None, interval: float, stall_s: float) -> int:
    old = _json(logs_dir(repo) / "track.json", {})
    if not isinstance(old, dict):
        old = {}
    while True:
        now = time.time()
        new = snapshot(repo, label)
        found = events(repo, old, new, stall_s, now)
        if found:
            _write_events(repo, found, new, now)
            print("\n".join(found), flush=True)
            return 0
        if run_ended(new, label):
            print("end: run done and no launchd agent left; nothing more to track", flush=True)
            return 3
        if old:
            old = {**old, "stall_seen": new["stall_seen"], "stall_told": new["stall_told"],
                   "notify": min(old.get("notify", 0), new["notify"]),
                   "verify": min(old.get("verify", 0), new["verify"]),
                   "suite": min(old.get("suite", new["suite"]), new["suite"])}
        time.sleep(interval)


def _short(s: float) -> str:
    s = int(s)
    return f"{s // 3600} h" if s >= 3600 else f"{s // 60} min" if s >= 60 else f"{s} s"


def pools_line(state: dict, fdir: Path, now: float) -> str:
    """`vibe-plan ready, chatgpt-plan waiting 2 h, old off (not-verified)`: empty without pools."""
    return ", ".join(p["name"] + " " + (
        "ready" if p["state"] == "ready" else
        "waiting" + (f" {_short(p['back_in_s'])}" if p["back_in_s"] is not None else "") if p["state"] == "waiting"
        else "off" + (f" ({p['why']})" if p["why"] else "")) for p in report._pools(state, fdir, now))


def summary(repo: Path, label: str | None) -> int:
    fdir = repo / ".factory"
    snap = snapshot(repo, label)
    tickets = _tickets(fdir)
    runs = _jsonl(fdir / "runs.jsonl")
    state = read_state(repo)
    usage = state.get("usage", {})
    print(f"status: {snap['status']} | {snap['message']}")
    print("milestones: " + ", ".join(f"{m} {s}" for m, s in snap["milestones"].items()))
    done = sum(1 for t in tickets if t.get("state") == "done")
    fixes = sum(1 for t in tickets if t.get("repairs") or t.get("repair_for"))
    print(f"tickets: {done} of {len(tickets)} done" + (f", {fixes} repairs" if fixes else "")
          + f" | sessions {len(runs)} | "
          f"USD {sum(r.get('cost_usd') or 0 for r in runs):.2f}")
    suite = _json(fdir / "suite.json", None)
    if isinstance(suite, dict):
        red = suite.get("red") if isinstance(suite.get("red"), list) else []
        print(f"suite: {suite.get('cmd') or ''}, " + (f"{len(red)} red" if red else
                                                        "failing, no test named" if suite.get("ok") is False
                                                        else "green"))
    for backend, u in (usage.items() if isinstance(usage, dict) else []):
        w = u.get("windows", {}) if isinstance(u, dict) else {}
        print(f"usage {backend}: " + ", ".join(f"{k} {v.get('utilization')}" for k, v in w.items()
                                               if isinstance(v, dict)))
    pools = pools_line(state, fdir, time.time())
    if pools:
        print(f"pools: {pools}")
    step = state.get("step")
    if isinstance(step, dict) and step.get("pool"):
        print(f"working: {step.get('ticket') or step.get('key')} on {step['pool']}"
              + (f" ({step['worker']})" if step.get("worker") else ""))
    if label:
        print(f"launchd {label}: {json.dumps(snap['launchd'])}")
    tail = _lines(logs_dir(repo) / "timeline.md")[-5:]
    if tail:
        print("recent:\n" + "\n".join(tail))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="track.py")
    p.add_argument("cmd", choices=["summary", "wait", "report"])
    p.add_argument("repo")
    p.add_argument("--label")
    p.add_argument("--interval", type=float, default=30)
    p.add_argument("--stall-s", type=float, default=900)
    p.add_argument("--json", action="store_true", help="report: print the JSON form")
    p.add_argument("--last", type=int, default=10, help="report: last N operations, 0 to 50 (default 10)")
    a = p.parse_args(argv)
    repo = Path(a.repo).expanduser().resolve()
    if not (repo / ".factory").is_dir():
        print(f"track: no .factory in {repo}", file=sys.stderr)
        return 2
    if a.cmd == "report":
        rep = report.build(repo, min(50, max(0, a.last)))
        print(json.dumps(rep) if a.json else report.render(rep))
        return 0
    label = a.label
    if not label:
        slug = read_state(repo).get("slug")
        label = label_for(slug) if isinstance(slug, str) and slug else None
    if a.cmd == "summary":
        return summary(repo, label)
    return wait(repo, label, a.interval, a.stall_s)


if __name__ == "__main__":
    sys.exit(main())
