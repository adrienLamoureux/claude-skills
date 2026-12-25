#!/usr/bin/env python3
"""What AGY Gemini, AGY Claude, Claude Code and Vibe have left, read by script and remembered account-wide in
<factory home>/capacity.json. No model call: `agy usage` and Claude Code's `/usage` cost no tokens, and Vibe reports
no figure, so only its refusals are kept.

Usage: capacity.py show | vibe-clear

Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Iterator, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

from handoff import HandoffError, atomic_write_json, strip_env  # noqa: E402
from launchd_common import factory_home, utc_iso  # noqa: E402
from tokens import compact_tokens  # noqa: E402

CAPACITY_FILE, LOCK_FILE, LEDGER_FILE = "capacity.json", "capacity.lock", "vibe-ledger.jsonl"
AGY_TIMEOUT_S, CLAUDE_TIMEOUT_S, SIGNIN_TIMEOUT_S = 30, 60, 15
MAX_AGE_S, STALE_S = 120, 1800
MESSAGE_LIMIT = 500
PARTNER_MARKERS = ("partner", "third", "3p", "claude", "anthropic", "gpt", "openai")
CLAUDE_LINES = (("five_hour", "five_hour", "Current session"),
                ("weekly", "seven_day", "Current week (all models)"))
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
RESET_RE = re.compile(r"(?:(?P<mon>[A-Za-z]{3,9}) (?P<day>\d{1,2})(?:,| at) )?"
                      r"(?P<h>1[0-2]|[1-9])(?::(?P<m>[0-5]\d))?(?P<ap>am|pm) \((?P<tz>[^)]+)\)")

LIMIT_OUTCOMES = ("turn_limit", "token_limit", "price_limit", "deadline", "length", "refusal")
MONEY_RE = re.compile(r"(?<!\d)2300(?!\d)|overage|pay-as-you-go|spending cap", re.I)
REFUSALS = (  # kind, error codes, wording; in the order of the table, after the money row
    ("plan", (), re.compile(r"plan upgrade|higher plan|requires a plan", re.I)),
    ("rate", ("rate_limit",), re.compile(r"(?<!\d)429(?!\d)|too many requests", re.I)),
    ("limit", ("usage_limit",), re.compile(r"(?<!\d)402(?!\d)|usage limit|allowance|quota|credit", re.I)),
    ("signin", ("invalid_api_key", "credential_unavailable", "sign_in_expired"), re.compile(r"(?<!\d)401(?!\d)|sign in", re.I)),
)
# Seconds before Vibe is asked again. None: only `capacity.py vibe-clear` ends it.
RETRY_S = {"money": None, "unreadable": None, "plan": 86400, "rate": 900, "limit": 21600, "signin": 21600,
           "setup": 86400, "missing": 300, "guard": 21600}  # missing: one run's PATH may lack what another has
UNKNOWN_RETRY_S, MAX_UNKNOWN_RETRY_S = 1800, 21600  # doubled per strike
# Vibe renews its sign-in every few minutes and must then save it. In the Keychain it could not under its lock, so the
# factory has a Vibe home of its own, with the sign-in in a file. It is inside ~/.vibe, which AGY's lock already hides.
SIGN_IN = "mkdir -p ~/.vibe/factory-kit && VIBE_HOME=~/.vibe/factory-kit VIBE_TOKEN_STORE=file vibe --setup"
REASONS = {
    "money": "Vibe spoke of pay-as-you-go: check it is off at console.mistral.ai, then run capacity.py vibe-clear.",
    "plan": "The Vibe plan does not include this model.",
    "rate": "Vibe was asked too often and refused for now.",
    "limit": "Vibe's allowance is used up.",
    "signin": f"Vibe is not signed in for the factory. In a terminal, run: {SIGN_IN}",
    "setup": "Vibe refused the way it was started or its settings.",
    "unknown": "Vibe failed for a reason factory-kit does not know.",
    "unreadable": "The capacity file was not readable, so what Vibe last said is lost; run capacity.py vibe-clear.",
}


def _number(value: object) -> Optional[float]:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:  # an integer too large for any figure
        return None
    return number if math.isfinite(number) else None


def _is_partner(text: str) -> bool:
    return any(marker in text.lower() for marker in PARTNER_MARKERS)


def _window_kind(text: str) -> Optional[str]:
    low = text.lower()
    return "weekly" if "week" in low else "five_hour" if "5h" in low or "five" in low else None


def _walk(node: object, pool: object) -> Iterator[Tuple[dict, object]]:
    if isinstance(node, dict):
        if _number(node.get("remaining_fraction")) is not None:
            yield node, node.get("pool") or pool
            return
        pool = node["name"] if isinstance(node.get("name"), str) else pool
    for child in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from _walk(child, pool)


def _parse_agy(data: object) -> Dict[str, dict]:
    """The windows as runs.jsonl keeps them. A label must say which pool and window it is, so one is completed only
    when its id alone would not."""
    out: Dict[str, dict] = {}
    for win, pool in _walk(data, None):
        label = str(win.get("id") or win.get("name") or win.get("window") or "quota")
        told = " ".join(str(win[k]) for k in ("id", "name", "window") if isinstance(win.get(k), str))
        if _window_kind(label) is None and _window_kind(told):
            label = f"{label} ({told})"
        owner = " ".join(str(v) for v in (told, pool, win.get("provider"), win.get("model")) if v)
        if _is_partner(owner) and not _is_partner(label):
            label = f"{pool if _is_partner(str(pool)) else 'partner'}: {label}"
        if label in out and pool:
            label = f"{pool}: {label}"
        out[label] = {"remaining_fraction": win["remaining_fraction"], "reset_time": win.get("reset_time")}
    return out


def agy_windows(agy_bin: str, env: Mapping[str, str]) -> Optional[Dict[str, dict]]:
    try:
        proc = subprocess.run([agy_bin, "usage", "--json"], capture_output=True, text=True, env=strip_env(env),
                              stdin=subprocess.DEVNULL, timeout=AGY_TIMEOUT_S, check=False)
        return (_parse_agy(json.loads(proc.stdout)) or None) if proc.returncode == 0 else None
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return None


def agy_signin(agy_bin: str, env: Mapping[str, str], stop: Callable[[], bool] = lambda: False) -> str:
    """"in", "out", "offline" or "" (it did not say, or `stop()` came first). Free: no model is asked. What it prints
    names the account, so it goes no further than this function."""
    if not agy_bin:
        return ""
    end = time.monotonic() + SIGNIN_TIMEOUT_S
    try:
        with subprocess.Popen([agy_bin, "login", "--status"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=strip_env(env), start_new_session=True) as proc:
            try:
                while True:
                    try:
                        said = proc.communicate(timeout=0.2)[0].decode("utf-8", "replace")
                        break
                    except subprocess.TimeoutExpired:
                        if stop():
                            return ""
                        if time.monotonic() >= end:
                            return "offline"
            finally:
                if proc.returncode is None:
                    os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ValueError):
        return ""
    if proc.returncode == 0:
        return "in"
    return "out" if "not signed in" in said else "offline" if "could not verify" in said else ""


def _epoch(value: object) -> Optional[float]:
    """An ISO 8601 time, or epoch seconds, as epoch seconds; Python 3.9 reads neither `Z` nor long fractions."""
    if not isinstance(value, str):
        return _number(value)
    try:
        when = datetime.fromisoformat(re.sub(r"\.\d+", "", value).replace("Z", "+00:00"))
        return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        return None


def split_agy(raw: Optional[Mapping[str, dict]], t: float) -> Tuple[Optional[dict], Optional[dict]]:
    """(AGY Gemini, AGY Claude) Readings from `agy_windows`; of two windows of one kind, the lower counts."""
    pools: Tuple[dict, dict] = ({}, {})
    for label, win in (raw or {}).items():
        kind, left = _window_kind(label), _number(win.get("remaining_fraction"))
        if kind is None or left is None:
            continue
        found, left = pools[_is_partner(label)], min(max(left, 0.0), 1.0)
        if kind not in found or left < found[kind]["remaining"]:
            found[kind] = {"id": label, "remaining": left, "resets_at": _epoch(win.get("reset_time"))}
    gemini, partner = ({"t": t, "windows": found} if found else None for found in pools)
    return gemini, partner


def _reset_epoch(text: str, now: float) -> Optional[float]:
    """`Dec 24 at 3:40pm (Europe/Dublin)`, without a year; None for any other form."""
    found = RESET_RE.match(text.strip())
    if not found:
        return None
    try:
        zone = ZoneInfo(found["tz"])
        today = datetime.fromtimestamp(now, zone)
        clock = {"hour": int(found["h"]) % 12 + (12 if found["ap"] == "pm" else 0),
                 "minute": int(found["m"] or 0), "second": 0, "microsecond": 0}
        if found["mon"] is None:
            when = today.replace(**clock)
            return (when if when.timestamp() > now else when + timedelta(days=1)).timestamp()
        month = MONTHS.index(found["mon"][:3].lower()) + 1
        years = (today.year - 1, today.year, today.year + 1)
        near = [today.replace(year=y, month=month, day=int(found["day"]), **clock).timestamp() for y in years]
        return min(near, key=lambda stamp: abs(stamp - now))
    except (KeyError, ValueError, OSError, OverflowError):
        return None


def claude_reading(claude_bin: str, env: Mapping[str, str], now: float) -> Optional[dict]:
    argv = [claude_bin, "-p", "/usage", "--output-format", "json", "--no-session-persistence", "--setting-sources", ""]
    env = dict(env, PYTHONDONTWRITEBYTECODE="1", npm_config_yes="false")
    env.pop("CLAUDE_EFFORT", None)
    env.pop("CLAUDE_CODE_EFFORT_LEVEL", None)
    try:
        factory_home().mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(argv, cwd=str(factory_home()), capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=CLAUDE_TIMEOUT_S, check=False)
        data = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return None
    if not isinstance(data, dict) or data.get("is_error") or not isinstance(data.get("result"), str):
        return None
    windows = {}
    for kind, wid, title in CLAUDE_LINES:
        line = re.search(rf"^{re.escape(title)}: (\d+(?:\.\d+)?)% used(?: · resets (.+))?", data["result"], re.M)
        if line:
            windows[kind] = {"id": wid, "remaining": max(0.0, round(1 - float(line[1]) / 100, 4)),
                             "resets_at": _reset_epoch(line[2] or "", now)}
    return {"t": now, "windows": windows} if windows else None


def _check_memory(data: object) -> dict:
    """The stored file with every key present; ValueError when a part of it cannot be relied on."""
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("not a version 1 capacity file")
    agy, claude, vibe = (data.get(key) for key in ("agy_raw", "claude", "vibe"))
    for entry in (agy, claude):
        if entry is not None and not (isinstance(entry, dict) and _number(entry.get("t")) is not None
                                      and isinstance(entry.get("windows"), dict)
                                      and all(isinstance(w, dict) for w in entry["windows"].values())):
            raise ValueError("a stored reading is malformed")
    for win in (claude or {"windows": {}})["windows"].values():
        if not isinstance(win.get("id"), str) or _number(win.get("remaining")) is None or (
                win.get("resets_at", "") is not None and _number(win.get("resets_at")) is None):
            raise ValueError("a stored window is malformed")
    if vibe is not None and not (
            isinstance(vibe, dict) and (vibe.get("until") is None or _number(vibe["until"]) is not None)
            and isinstance(vibe.get("kind"), str) and isinstance(vibe.get("reason"), str)
            and isinstance(vibe.get("strikes"), int) and _number(vibe.get("t")) is not None):
        raise ValueError("the stored Vibe refusal is malformed")
    return {"version": 1, "agy_raw": agy, "claude": claude, "vibe": vibe}


def _empty(vibe: Optional[dict] = None) -> dict:
    return {"version": 1, "agy_raw": None, "claude": None, "vibe": vibe}


def _unreadable(now: float) -> dict:
    return {"until": None, "kind": "unreadable", "reason": REASONS["unreadable"], "t": now, "strikes": 1}


@contextmanager
def _memory(now: float) -> Iterator[dict]:
    """The capacity file under its lock; what the caller changes is written back by an atomic replace."""
    home = factory_home()
    home.mkdir(parents=True, exist_ok=True)
    with open(home / LOCK_FILE, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for left in home.glob(f".{CAPACITY_FILE}-*.tmp"):  # of a killed writer: every writer holds this lock
            with suppress(OSError):
                left.unlink()
        path, data, bad = home / CAPACITY_FILE, _empty(), False
        try:
            data = _check_memory(json.loads(path.read_bytes()))
        except FileNotFoundError:
            pass
        except (ValueError, RecursionError):
            os.replace(path, path.with_name(path.name + ".bad"))
            bad = True
        before = json.dumps(data, sort_keys=True)
        if bad:
            data["vibe"] = _unreadable(now)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            atomic_write_json(path, data)


def _peek(now: float) -> dict:
    """The memory, or, when it cannot be had at all, one that holds Vibe back."""
    try:
        with _memory(now) as data:
            return data
    except (OSError, HandoffError):
        return _empty(_unreadable(now))


def _keep(key: str, value: dict, now: float) -> None:
    try:
        with _memory(now) as data:
            data[key] = value
    except (OSError, HandoffError) as exc:
        print(f"capacity: reading not saved: {exc}", file=sys.stderr)


def _current(reading: Optional[dict], now: float, max_age_s: float) -> Optional[dict]:
    """The reading, if it is 0 to `max_age_s` old and no window of it has reset since."""
    if reading is None or not 0 <= now - reading["t"] <= max_age_s:
        return None
    resets = [_epoch(w.get("resets_at", w.get("reset_time"))) for w in reading["windows"].values()]
    return None if any(at is not None and at <= now for at in resets) else reading


def _agy_now(agy_bin: str, env: Mapping[str, str], last: Optional[dict], now: float,
             max_age_s: float) -> Tuple[Optional[dict], Optional[dict], Optional[dict]]:
    """(agy_raw, AGY Gemini, AGY Claude): a recent reading, a new one, else the last one where it still counts."""
    raw = _current(last, now, max_age_s) if max_age_s > 0 else None
    if raw is None:
        windows = agy_windows(agy_bin, env)
        if windows:
            raw = {"t": now, "windows": windows}
            _keep("agy_raw", raw, now)
    if raw is not None:
        return (raw, *split_agy(raw["windows"], raw["t"]))
    pools = split_agy(last["windows"], last["t"]) if last else (None, None)
    gemini, partner = (_current(pool, now, STALE_S) for pool in pools)  # each pool by its own resets
    return (last if gemini or partner else None), gemini, partner


def _claude_now(claude_bin: str, env: Mapping[str, str], last: Optional[dict], now: float,
                max_age_s: float) -> Optional[dict]:
    reading = _current(last, now, max_age_s) if max_age_s > 0 else None
    if reading is None:
        reading = claude_reading(claude_bin, env, now)
        if reading:
            _keep("claude", reading, now)
    return reading or _current(last, now, STALE_S)


def gather(agy_bin: str, claude_bin: str, env: Mapping[str, str], now: float, *, max_age_s: float = MAX_AGE_S) -> dict:
    """The four capacities. An empty binary skips that tool. `max_age_s=0` always reads anew."""
    memory = _peek(now)
    raw = gemini = partner = claude = None
    if agy_bin:
        raw, gemini, partner = _agy_now(agy_bin, env, memory["agy_raw"], now, max_age_s)
    if claude_bin:
        claude = _claude_now(claude_bin, env, memory["claude"], now, max_age_s)
    vibe = _vibe_held(_peek(now)["vibe"], now)  # read again: a run may have refused while the tools answered
    return {"agy": gemini, "agy_claude": partner, "claude": claude, "agy_raw": raw,
            "vibe": {k: vibe[k] for k in ("until", "kind", "reason")} if vibe else None}


def state_figures(cap: dict, reserves: dict) -> Tuple[dict, dict]:
    """state.json "usage" and "limits": use against the most a run may use, by window id."""
    usage: Dict[str, dict] = {}
    limits: Dict[str, dict] = {}
    for backend, key in (("agy", "agy"), ("agy-claude", "agy_claude"), ("claude", "claude")):
        reading = cap.get(key)
        if not reading:
            continue
        usage[backend] = {"seen_at": reading["t"], "windows": {
            w["id"]: {"utilization": round(1 - w["remaining"], 4), "resets_at": w["resets_at"]}
            for w in reading["windows"].values()}}
        if backend in reserves:
            limits[backend] = {w["id"]: round(1 - reserves[backend][kind], 4)
                               for kind, w in reading["windows"].items() if kind in reserves[backend]}
    return usage, limits


def vibe_home() -> Path:
    return Path.home() / ".vibe" / "factory-kit"


def vibe_signed_in_at() -> Optional[float]:
    """When the factory's Vibe sign-in was last saved, None without one. The file is never opened."""
    try:
        return (vibe_home() / "oidc_tokens.json").stat().st_mtime
    except OSError:
        return None


def _vibe_held(vibe: Optional[dict], now: float) -> Optional[dict]:
    """The refusal while it holds: until its time, or, for a lost sign-in, until a newer one was saved."""
    if vibe is None or (vibe["until"] is not None and vibe["until"] <= now):
        return None
    if vibe["kind"] == "signin" and (vibe_signed_in_at() or 0) > vibe["t"]:
        return None
    return vibe


def vibe_refused(kind: str, reason: str, now: float) -> dict:
    """Remember that Vibe cannot be asked. A refusal with no end is never replaced by one that has an end."""
    with _memory(now) as data:
        prev = data["vibe"]
        strikes = prev["strikes"] + 1 if prev and prev["kind"] == kind else 1
        delay = RETRY_S.get(kind, min(UNKNOWN_RETRY_S * 2 ** min(strikes - 1, 10), MAX_UNKNOWN_RETRY_S))
        until = None if delay is None else now + delay
        if not (prev and prev["until"] is None and until is not None):
            data["vibe"] = {"until": until, "kind": kind, "reason": reason, "t": now, "strikes": strikes}
        return dict(data["vibe"])


def vibe_worked() -> None:
    with _memory(time.time()) as data:
        if data["vibe"] and data["vibe"]["until"] is not None:
            data["vibe"] = None


def vibe_clear() -> bool:
    with _memory(time.time()) as data:
        held, data["vibe"] = data["vibe"] is not None, None
    return held


def classify_vibe(export: Optional[dict], returncode: int) -> dict:
    """{"result": "worked"|"limit"|"stopped"|"unavailable", "kind", "reason"}; `kind` only when unavailable."""
    export = export if isinstance(export, dict) else {}
    outcome = export.get("outcome")
    error = export.get("error") if isinstance(export.get("error"), dict) else {}
    code, message = str(error.get("code") or "").lower(), str(error.get("message") or "")
    if outcome == "finished":
        return {"result": "worked", "kind": "", "reason": "Vibe finished."}
    if outcome in LIMIT_OUTCOMES or returncode == 124:
        why = outcome if outcome in LIMIT_OUTCOMES else "time limit"
        return {"result": "limit", "kind": "", "reason": f"Vibe stopped at a limit ({why}) before it finished."}
    if outcome == "terminated":
        return {"result": "stopped", "kind": "", "reason": "Vibe was stopped before it finished."}
    if MONEY_RE.search(f"{code} {message}"):  # first, whatever the code says
        kind = "money"
    else:
        kind = next((k for k, codes, _ in REFUSALS if code in codes), None) or next(
            (k for k, _, words in REFUSALS if words.search(message)), None)
        kind = kind or ("setup" if outcome in ("usage_error", "config_error") else "unknown")
    return {"result": "unavailable", "kind": kind, "reason": REASONS[kind]}


def vibe_figures(export: Optional[dict]) -> dict:
    """Vibe's input count includes what was cached; the report's shape keeps the two apart."""
    export = export if isinstance(export, dict) else {}
    usage = export.get("usage") if isinstance(export.get("usage"), dict) else {}
    cached = max(_number(usage.get("cached_input_tokens")) or 0, 0)
    total = _number(usage.get("input_tokens"))
    cost = _number(export.get("cost_usd"))
    tokens = compact_tokens({"input_tokens": None if total is None else max(total - cached, 0),
                             "cache_read_input_tokens": cached, "output_tokens": usage.get("output_tokens")})
    return {"tokens": tokens, "cost_usd": cost if cost is not None and cost >= 0 else None}


def log_vibe(entry: dict) -> None:
    line = dict(entry, message=str(entry.get("message") or "")[:MESSAGE_LIMIT])
    factory_home().mkdir(parents=True, exist_ok=True)
    with open(factory_home() / LEDGER_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def _when(epoch: float) -> str:
    try:
        return utc_iso(epoch)
    except (ValueError, OverflowError, OSError):  # a stored time no calendar holds
        return "unknown"


def _show() -> None:
    memory, now = _peek(time.time()), time.time()
    raw, vibe = memory["agy_raw"], _vibe_held(memory["vibe"], now)
    gemini, partner = split_agy(raw["windows"], raw["t"]) if raw else (None, None)
    for name, reading in (("AGY Gemini", gemini), ("AGY Claude", partner), ("Claude Code", memory["claude"])):
        parts = [f"{'5-hour' if kind == 'five_hour' else kind} {w['remaining']:.0%} left"
                 + (f" (reset: {_when(w['resets_at'])})" if w["resets_at"] else "")
                 for kind, w in (reading or {"windows": {}})["windows"].items()]
        age = f"; read {now - reading['t']:.0f} s ago" if reading else ""
        print(f"{name}: {', '.join(parts) or 'never read'}{age}")
    if not vibe:
        print("Vibe: not held back")
    else:
        end = "until capacity.py vibe-clear" if vibe["until"] is None else f"asked again: {_when(vibe['until'])}"
        print(f"Vibe: not available: {vibe['reason']} ({end})")


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="capacity.py", description="The capacities factory-kit remembers.")
    parser.add_argument("command", choices=("show", "vibe-clear"))
    if parser.parse_args(argv).command == "show":
        _show()
    else:
        print("Vibe can be asked again." if vibe_clear() else "Nothing to clear: Vibe is not held back.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
