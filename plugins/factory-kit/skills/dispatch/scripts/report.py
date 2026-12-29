"""factory-kit run report (contract C4): capacity, progress, who did what and the last operations, from .factory.

  build(repo, last, now) -> dict    the JSON `track.py report --json` prints
  render(rep) -> str                the text `track.py report` prints

Read-only: it writes nothing and calls neither launchctl nor a model. Odd or missing files give empty
or null figures, never an exception. It reads no scenario, gate output line or failure text, and cuts
every string to 200 characters, control characters replaced, `<repo>.scenarios` shown as `<scenarios>`.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import batch_count  # noqa: E402
from pause import pause_requested  # noqa: E402
from tokens import compact_tokens  # noqa: E402

VERSION = 1
MAX_LAST = 50
CUT = 200
TAIL_BYTES = 256 * 1024
STATUSES = ("running", "sleeping", "paused", "needs-user", "done", "stopped")
TOKEN_KEYS = ("input", "cache_write", "cache_read", "output")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# The ids of runs.jsonl and state.json as a person reads them; the JSON keeps the ids.
NAMES = {"claude": "Claude Code", "agy": "AGY Gemini", "agy-claude": "AGY Claude", "vibe": "Vibe",
         "claude-backup": "Claude Code (backup)"}


# ---- tolerant readers
def _json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _jsonl(path: Path) -> list:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _dicts(items) -> list:
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def _str(x):
    return x if isinstance(x, str) else None


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


# ---- tokens
def _step_logs(fdir: Path) -> dict:
    """{seq: path} for .factory/steps/<seq>-*.jsonl, symlinks skipped."""
    out = {}
    try:
        names = list((fdir / "steps").iterdir())
    except OSError:
        return out
    for p in names:
        head = p.name.split("-", 1)[0]
        if p.suffix == ".jsonl" and head.isdigit() and not p.is_symlink():
            out[int(head)] = p
    return out


def _log_tokens(path: Path):
    """compact tokens from the last result event in the last 256 KB of a session log, else None."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - TAIL_BYTES))
            data = fh.read()
    except OSError:
        return None
    for line in reversed(data.decode("utf-8", "replace").splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "result":
            return compact_tokens(ev.get("usage"))
    return None


def _compact(raw):
    """A runs.jsonl `tokens` value in the C4 shape, or None."""
    if not isinstance(raw, dict):
        return None
    vals = [raw.get(k) for k in TOKEN_KEYS]
    if any(_num(v) is None for v in vals):
        return None
    return {k: int(v) for k, v in zip(TOKEN_KEYS, vals)}


# ---- groups
def _group(name: str, runs: list) -> dict:
    toks = [r["tokens"] for r in runs if r["tokens"]]
    costs = [r["cost_usd"] for r in runs if r["cost_usd"] is not None]
    return {"name": name, "sessions": len(runs), "unknown_tokens": len(runs) - len(toks),
            "unknown_cost": len(runs) - len(costs),
            "cost_usd": round(sum(costs), 6) if costs else None,
            "tokens": {k: sum(t[k] for t in toks) for k in TOKEN_KEYS} if toks else None}


def _groups(runs: list, field: str) -> list:
    names = sorted({r[field] or "unknown" for r in runs})
    return [_group(n, [r for r in runs if (r[field] or "unknown") == n]) for n in names]


# ---- sections
def _step(state: dict, now: float):
    if state.get("status") != "running":
        return None
    rec, script = state.get("step"), state.get("script")
    if isinstance(rec, dict) and _str(rec.get("key")):
        key, started = rec["key"], _num(rec.get("started"))
        return {"key": key, "kind": _str(rec.get("kind")) or _kind(key), "ticket": _str(rec.get("ticket")),
                "role": _str(rec.get("role")), "model": _str(rec.get("model")), "effort": _str(rec.get("effort")) or "",
                "attempt": int(_num(rec.get("attempt")) or 0),
                "age_s": round(now - started, 1) if started else None}
    if isinstance(script, dict) and _str(script.get("key")):
        key, started = script["key"], _num(script.get("started"))
        return {"key": key, "kind": _str(script.get("kind")) or _kind(key), "ticket": _str(script.get("ticket")) or None,
                "role": None, "model": None, "effort": "", "attempt": 0,
                "age_s": round(now - started, 1) if started else None}
    return None


def _kind(key: str) -> str:
    parts = key.split(":")
    return parts[1] if len(parts) > 1 else ""


def _progress(fdir: Path):
    store = _json(fdir / "tickets.json", {})
    tickets = _dicts(store.get("tickets", []) if isinstance(store, dict) else store)
    state_of = {t.get("id"): t.get("state") for t in tickets}
    n = {s: sum(1 for t in tickets if t.get("state") == s) for s in ("done", "dropped", "needs-user")}
    counts = {"total": len(tickets), "done": n["done"], "dropped": n["dropped"], "needs_user": n["needs-user"],
              "open": len(tickets) - n["done"] - n["dropped"] - n["needs-user"]}
    data = _json(fdir / "milestones.json", {})
    raw_ms = _dicts(data.get("milestones", []) if isinstance(data, dict) else [])
    if raw_ms:
        out = []
        for m in raw_ms:
            if "id" not in m:
                continue
            listed = m.get("tickets") if isinstance(m.get("tickets"), list) else []
            ids = [t.get("id") if isinstance(t, dict) else t for t in listed]
            out.append({"id": str(m["id"]), "state": _str(m.get("state")) or "unknown",
                        "tickets_done": sum(1 for i in ids if state_of.get(i) == "done"), "tickets_total": len(ids)})
        return counts, out
    hdata = _json(fdir / "record.json", {}) or _json(fdir.parent / ".handoff" / "milestone.json", {})
    out = []
    for m in _dicts(hdata.get("milestones", []) if isinstance(hdata, dict) else []):
        if "id" not in m:
            continue
        st = _str(m.get("state")) or "unknown"
        if st == "accepted":
            st = "done"
        out.append({"id": str(m["id"]), "state": st,
                    "tickets_done": 1 if st == "done" else 0, "tickets_total": 1})
    return counts, out


def _defaults(backend: str) -> dict:
    if backend == "claude":
        return {"five_hour": 0.80, "seven_day": 0.75}
    return {}


def _windows(state: dict, fdir: Path, now: float) -> list:
    run_limits, config = _dict(state.get("limits")), _dict(_json(fdir / "config.json", {}))
    out = []
    for backend, use in _dict(state.get("usage")).items():
        seen = _num(_dict(use).get("seen_at"))
        for name, w in _dict(_dict(use).get("windows")).items():
            w = _dict(w)
            limit, source = _num(_dict(run_limits.get(backend)).get(name)), "run"
            if limit is None:
                cfg = _dict(_dict(_dict(config.get("backends")).get(backend)).get("limits"))
                limit = _num(cfg.get(name))
                limit = limit if limit is not None else _num(_defaults(backend).get(name))
                source = "config"
            resets = _num(w.get("resets_at"))
            out.append({"backend": str(backend), "name": str(name), "utilization": _num(w.get("utilization")),
                        "limit": limit, "limit_source": source if limit is not None else None,
                        "resets_in_s": round(resets - now, 1) if resets else None,
                        "seen_age_s": round(now - seen, 1) if seen else None})
    return out


def _in(t, now: float):
    t = _num(t)
    return round(t - now, 1) if t else None


def _staffing(state: dict, now: float):
    """The last decision on who works, or None: a dispatcher before 1.1.0 wrote none."""
    raw = state.get("staffing")
    if not isinstance(raw, dict):
        return None
    con = raw.get("contractor")
    if isinstance(con, dict):
        con = {"on": con.get("on") is True, "ready": con.get("ready") is True, "kind": _str(con.get("kind")) or "",
               "reason": _str(con.get("reason")) or "", "until_in_s": _in(con.get("until"), now)}
    else:
        con = None
    return {"who": _str(raw.get("who")) or "", "reason": _str(raw.get("reason")) or "",
            "until_in_s": _in(raw.get("until"), now), "contractor": con}


def _worker(line: dict) -> str:
    backend = _str(line.get("backend")) or ""
    return "claude-backup" if backend == "claude" and line.get("role") == "contractor" else backend


def _at(t: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(t))


def _op(kind, key, ticket, t, outcome, **kw) -> dict:
    op = {"kind": kind, "key": key, "ticket": ticket, "role": None, "model": None, "effort": None, "t": t,
          "at": _at(t), "duration_s": None, "cost_usd": None, "tokens": None, "outcome": outcome, "detail": ""}
    op.update(kw)
    return op


def _sessions(fdir: Path) -> list:
    logs, runs = None, []
    for line in _jsonl(fdir / "runs.jsonl"):
        if "tokens" in line:
            tokens = _compact(line["tokens"])
        else:
            logs = _step_logs(fdir) if logs is None else logs
            seq = _num(line.get("seq"))
            path = logs.get(int(seq)) if seq is not None else None
            tokens = _log_tokens(path) if path else None
        start, end = _num(line.get("start")), _num(line.get("end"))
        runs.append({"key": _str(line.get("key")) or "", "ticket": _str(line.get("ticket")),
                     "role": _str(line.get("role")), "model": _str(line.get("model")),
                     "effort": _str(line.get("effort")), "t": end or start or 0.0,
                     "worker": _worker(line), "order": _str(line.get("order")) or "",
                     "duration_s": round(end - start, 1) if start and end else None,
                     "cost_usd": _num(line.get("cost_usd")), "tokens": tokens,
                     "outcome": _str(line.get("outcome")) or ""})
    return runs


def _limit_stops(fdir: Path) -> dict:
    """How many `limit-hit` notices notify.log holds; no key when none, so such a run reports as before."""
    try:
        lines = (fdir / "notify.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    stops = sum(": limit-hit \u2014 " in line for line in lines)
    return {"limit_stops": stops} if stops else {}


def _work_batches(fdir: Path) -> dict:
    """The batches of work orders per milestone and round; no key when there are none."""
    milestones = _dict(_json(fdir / "record.json", {})).get("milestones")
    found = batch_count.rows(_dicts(milestones))
    return {"work_batches": found} if found else {}


def build(repo: Path, last: int = 10, now: float = None) -> dict:
    repo = Path(repo)
    fdir, now = repo / ".factory", time.time() if now is None else now
    last = max(0, min(MAX_LAST, last))
    state = _dict(_json(fdir / "state.json", {}))
    status = state.get("status") if state.get("status") in STATUSES else "absent"
    beat = _num(state.get("last_beat"))
    requested = pause_requested(fdir)
    runs = _sessions(fdir)
    ops = [_op("session", r["key"], r["ticket"], r["t"], r["outcome"], role=r["role"], model=r["model"],
               effort=r["effort"], duration_s=r["duration_s"], cost_usd=r["cost_usd"], tokens=r["tokens"],
               detail=f"order {r['order']}" if r["order"] else "")
           for r in runs]
    for g in _jsonl(fdir / "gates.jsonl"):
        ops.append(_op("gate", _str(g.get("key")) or "", _str(g.get("ticket")), _num(g.get("t")) or 0.0,
                       "pass" if g.get("ok") is True else "fail"))
    for v in _jsonl(fdir / "verify.jsonl"):
        failed = len(v["failed"]) if isinstance(v.get("failed"), list) else 0
        ops.append(_op("verify", _str(v.get("key")) or "", _str(v.get("milestone")), _num(v.get("t")) or 0.0,
                       "pass" if v.get("ok") is True else "fail",
                       detail=f"{int(_num(v.get('passed')) or 0)} passed, {failed} failed"))
    for s in _jsonl(fdir / "suite.jsonl"):
        n = lambda k: len(s[k]) if isinstance(s.get(k), list) else 0  # noqa: E731
        ops.append(_op("suite", _str(s.get("key")) or "", _str(s.get("after")) or None, _num(s.get("t")) or 0.0,
                       "pass" if s.get("ok") is True else "fail",
                       detail=f"{int(_num(s.get('red')) or 0)} red, {n('new')} new, {n('told')} told"))
    ops.sort(key=lambda o: o["t"], reverse=True)
    tickets, milestones = _progress(fdir)
    rep = {"version": VERSION, "repo": str(repo), "slug": _str(state.get("slug")) or "",
           "generated_at": now, "status": status, "message": _str(state.get("message")) or "",
           "beat_age_s": round(now - beat, 1) if beat else None, "step": _step(state, now),
           "pause": {"supported": state.get("pausable") is True, "requested": requested,
                     "pending": requested and status in ("running", "sleeping")},
           "tickets": tickets, "milestones": milestones, "totals": _group("total", runs),
           "by_role": _groups(runs, "role"), "by_model": _groups(runs, "model"),
           "by_worker": _groups(runs, "worker"), "staffing": _staffing(state, now),
           "windows": _windows(state, fdir, now), "operations": ops[:last]}
    rep.update(_limit_stops(fdir))
    rep.update(_work_batches(fdir))
    return _clean(rep, f"{repo}.scenarios")


def _clean(obj, hidden: str, top: bool = True):
    """Every string: the scenarios folder named `<scenarios>`, control characters spaces, 200 characters."""
    if isinstance(obj, str):
        return _CONTROL.sub(" ", obj.replace(hidden, "<scenarios>"))[:CUT]
    if isinstance(obj, list):
        return [_clean(x, hidden, False) for x in obj]
    if isinstance(obj, dict):
        return {k: (_CONTROL.sub(" ", v) if top and k == "repo" else _clean(v, hidden, False))
                for k, v in obj.items()}
    return obj


# ---- text
def _count(n) -> str:
    if n is None:
        return "unknown"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _span(s) -> str:
    if s is None:
        return "unknown"
    s = abs(int(s))
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min" if s >= 60 else f"{s} s"


def _pct(x) -> str:
    return "unknown" if x is None else f"{x * 100:.0f}%"


def _group_text(g: dict) -> str:
    t = g["tokens"]
    toks = "unknown" if t is None else ", ".join(f"{k.replace('_', ' ')} {_count(t[k])}" for k in TOKEN_KEYS)
    cost = "unknown" if g["cost_usd"] is None else f"USD {g['cost_usd']:.2f}"
    line = f"{g['sessions']} sessions, tokens {toks}, cost {cost}"
    if g["unknown_tokens"] or g["unknown_cost"]:
        line += f" ({max(g['unknown_tokens'], g['unknown_cost'])} sessions without figures are not counted)"
    return line


def _name(ident: str) -> str:
    return NAMES.get(ident, ident)


def _contractor_text(con: dict) -> str:
    if not con["on"]:
        return "off"
    if con["ready"]:
        return "ready"
    if con["kind"] == "batches":  # nothing is wrong with Vibe, and no order of this round will ask it
        return "not offered: no batch of work orders is left in this round, offered again in the next round or milestone"
    s = con["until_in_s"]
    again = ("not asked again until you run capacity.py vibe-clear" if s is None else
             "asked again at the next order" if s <= 0 else f"asked again in {_span(s)}")
    return f"not available: {con['reason'].rstrip('.')}, {again}"


def _staffing_lines(st) -> list:
    if not st:
        return []
    lines = [f"who works: {st['reason']}"]
    if st["contractor"]:
        lines.append(f"contractor: {_contractor_text(st['contractor'])}")
    return lines


def _limit_lines(stops: int) -> list:
    return [f"limit stops: {stops} (each is a limit-hit line in .factory/notify.log)"] if stops else []


def _batch_lines(rows: list) -> list:
    told = ", ".join(f"{r['milestone']} round {r['round']}: {r['batches']}" for r in rows)
    return [f"work order batches: {told}"] if rows else []


def render(rep: dict) -> str:
    out = [f"status: {rep['status']} | {rep['message']}"]
    s = rep["step"]
    if s:
        who = " ".join(x for x in (s["role"], s["model"], s["effort"]) if x)
        out.append(f"step: {s['key']}" + (f" ({who})" if who else "") + f", running {_span(s['age_s'])}")
    p = rep["pause"]
    out.append("pause: " + ("asked, the run stops after its current step" if p["pending"] else
                            "asked" if p["requested"] else "not asked" if p["supported"] else
                            "not supported: the dispatcher is older than 0.5.0"))
    out.append("milestones: " + (", ".join(f"{m['id']} {m['state']} {m['tickets_done']}/{m['tickets_total']}"
                                           for m in rep["milestones"]) or "none"))
    t = rep["tickets"]
    out.append(f"tickets: {t['done']} of {t['total']} done, {t['dropped']} dropped, "
               f"{t['needs_user']} need you, {t['open']} open")
    out += _staffing_lines(rep["staffing"])
    out += _limit_lines(rep.get("limit_stops", 0))
    out += _batch_lines(rep.get("work_batches", []))
    for w in rep["windows"]:
        line = f"usage {_name(w['backend'])} {w['name']}: {_pct(w['utilization'])}"
        if w["limit"] is not None:
            line += f" of a {_pct(w['limit'])} limit" + (" (from config.json)" if w["limit_source"] == "config" else "")
        r = w["resets_in_s"]
        out.append(line + ("" if r is None else ", reset since the last reading" if r < 0
                           else f", resets in {_span(r)}"))
    out.append("total: " + _group_text(rep["totals"]))
    for label, key in (("by worker", "by_worker"), ("by role", "by_role"), ("by model", "by_model")):
        out.append(f"{label}: " + ("none" if not rep[key] else "; ".join(
            f"{_name(g['name']) if key == 'by_worker' else g['name']} {_group_text(g)}" for g in rep[key])))
    out.append("last operations:")
    for o in rep["operations"]:
        extra = " ".join(x for x in (o["model"], o["detail"]) if x)
        out.append(f"  {o['at']} {o['kind']} {o['key']} {o['outcome']}" + (f" ({extra})" if extra else "")
                   + ("" if o["tokens"] is None and o["cost_usd"] is None else
                      f" {_count(sum(o['tokens'].values())) if o['tokens'] else 'unknown'} tokens"))
    return "\n".join(out)
