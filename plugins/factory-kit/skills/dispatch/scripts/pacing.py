"""Per-backend allowance and the Claude stream parser (frozen contract C1).

Pure functions and one parser class, standard library only. Nothing here
spawns a process or touches the network.

Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_backends.py
"""
from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

AUTH_MARKERS = (
    "failed to authenticate",
    "please run /login",
    "invalid api key",
    "oauth token has expired",
)
CLAUDE_WINDOWS = ("five_hour", "seven_day")
RAW_ERROR_MAX = 2000
# What a worker CLI's error text means; a limit wins when both match.
LIMIT_MARKERS = re.compile(
    r"usage limit|rate limit|limit reached|quota|too many requests|\b(?:402|429)\b")
AUTH_TEXT_MARKERS = re.compile(
    r"not logged in|log in|login required|unauthorized|\b401\b|invalid api key|token expired")


def classify(text: str) -> str:
    """"limit", "auth" or "": what an error text says. A limit wins over an auth match."""
    low = text.lower() if isinstance(text, str) else ""
    if LIMIT_MARKERS.search(low):
        return "limit"
    if AUTH_TEXT_MARKERS.search(low):
        return "auth"
    return ""


@dataclass
class Window:
    utilization: float  # 0-1 fraction
    resets_at: int  # epoch seconds
    status: str  # "allowed" | "allowed_warning" | "rejected" | "" when absent


@dataclass
class Usage:
    backend: str  # "claude"
    windows: dict[str, Window]  # claude: "five_hour", "seven_day"
    seen_at: int  # epoch seconds when read


@dataclass
class StepResult:
    """The common result every backend parser returns."""

    backend: str
    exit_code: int | None  # as passed to result(); None when we killed the step
    cost_usd: float | None  # None when the backend reports no cost
    tokens: dict | None  # token usage as the backend reports it, or None
    usage: Usage | None  # last snapshot
    snapshots: list[Usage] = field(default_factory=list)  # every snapshot, in order
    is_error: bool = True  # claude: result["is_error"]; True when no result event
    auth_expired: bool = False
    rate_limited: bool = False
    final_text: str = ""  # claude: result["result"], else ""
    lines: int = 0  # JSON lines parsed
    unavailable: bool = False  # could not start or reach its model: handled like a limit with no reset time
    raw_error: str = ""  # the CLI's own error text, at most RAW_ERROR_MAX characters


class EventParser(Protocol):
    usage: Usage | None
    rejected_at: float | None  # now() when a "rejected" status was first seen

    def feed(self, line: str) -> None:
        """Ignores blank and non-JSON lines."""

    def result(self, exit_code: int | None) -> StepResult: ...


def _num(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value)


def _window(raw: object) -> Window | None:
    if not isinstance(raw, dict):
        return None
    status = raw.get("status")
    status = status if isinstance(status, str) else ""
    util = raw.get("utilization")
    if isinstance(util, (int, float)) and not isinstance(util, bool):
        utilization = float(util)
    else:
        utilization = 1.0 if status == "rejected" else 0.0
    return Window(utilization, int(_num(raw.get("resetsAt"))), status)


def parse_rate_limit(event: dict, now: int) -> Usage | None:
    """One claude rate_limit_event -> Usage, or None when it carries no window."""
    info = event.get("rate_limit_info") if isinstance(event, dict) else None
    if not isinstance(info, dict):
        return None
    windows: dict[str, Window] = {}
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for name, raw in unified.items():
            win = _window(raw)
            if win is not None:
                windows[str(name)] = win
    if not windows:
        kind = info.get("rateLimitType")
        if kind in CLAUDE_WINDOWS:
            win = _window({"status": info.get("status"), "resetsAt": info.get("resetsAt")})
            if win is not None:
                windows[kind] = win
    if not windows:
        return None
    return Usage("claude", windows, int(now))


def wait_until(usage: Usage | None, limits: dict[str, float], now: int) -> int | None:
    """Largest resets_at among blocking windows, or None.

    Backend-neutral: reads only usage.windows and the limits dict.
    """
    if usage is None:
        return None
    blocking = []
    for name, win in usage.windows.items():
        if win.resets_at <= now:
            continue
        over = name in limits and win.utilization >= limits[name]
        if win.status == "rejected" or over:
            blocking.append(win.resets_at)
    return max(blocking) if blocking else None


def usage_to_json(usage: Usage | None) -> dict | None:
    if usage is None:
        return None
    return {
        "backend": usage.backend,
        "windows": {
            name: {"utilization": w.utilization, "resets_at": w.resets_at, "status": w.status}
            for name, w in usage.windows.items()
        },
        "seen_at": usage.seen_at,
    }


def usage_from_json(data: dict | None) -> Usage | None:
    if not isinstance(data, dict):
        return None
    windows = {}
    raw_windows = data.get("windows")
    for name, raw in (raw_windows.items() if isinstance(raw_windows, dict) else ()):
        if not isinstance(raw, dict):
            continue
        status = raw.get("status")
        windows[str(name)] = Window(
            _num(raw.get("utilization")),
            int(_num(raw.get("resets_at"))),
            status if isinstance(status, str) else "",
        )
    return Usage(str(data.get("backend") or "claude"), windows, int(_num(data.get("seen_at"))))


class ClaudeStreamParser:
    """Parses `claude -p --output-format stream-json --verbose` lines."""

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self.usage: Usage | None = None
        self.rejected_at: float | None = None
        self.snapshots: list[Usage] = []
        self.lines = 0
        self._result: dict | None = None
        self._assistant_texts: list[str] = []
        self._rejected = False

    def feed(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        self.lines += 1
        kind = event.get("type")
        if kind == "rate_limit_event":
            self._on_rate_limit(event)
        elif kind == "assistant":
            self._on_assistant(event)
        elif kind == "result":
            self._result = event

    def _mark_rejected(self) -> None:
        self._rejected = True
        if self.rejected_at is None:
            self.rejected_at = self._now()

    def _on_rate_limit(self, event: dict) -> None:
        info = event.get("rate_limit_info")
        if isinstance(info, dict) and info.get("status") == "rejected":
            self._mark_rejected()
        usage = parse_rate_limit(event, int(self._now()))
        if usage is None:
            return
        if any(w.status == "rejected" for w in usage.windows.values()):
            self._mark_rejected()
        self.usage = usage
        self.snapshots.append(usage)

    def _on_assistant(self, event: dict) -> None:
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    self._assistant_texts.append(text)

    def result(self, exit_code: int | None) -> StepResult:
        res = self._result
        final_text = ""
        is_error = True
        cost = None
        tokens = None
        if res is not None:
            text = res.get("result")
            final_text = text if isinstance(text, str) else ""
            is_error = bool(res.get("is_error", True))
            cost_raw = res.get("total_cost_usd")
            if isinstance(cost_raw, (int, float)) and not isinstance(cost_raw, bool):
                cost = float(cost_raw)
            usage_raw = res.get("usage")
            tokens = usage_raw if isinstance(usage_raw, dict) else None
        haystacks = [t.lower() for t in self._assistant_texts] + [final_text.lower()]
        auth = any(m in h for h in haystacks for m in AUTH_MARKERS)
        limited = self._rejected or (res is not None and is_error and "limit" in final_text.lower())
        return StepResult(
            backend="claude",
            exit_code=exit_code,
            cost_usd=cost,
            tokens=tokens,
            usage=self.usage,
            snapshots=list(self.snapshots),
            is_error=is_error,
            auth_expired=auth,
            rate_limited=limited,
            final_text=final_text,
            lines=self.lines,
        )
