"""What a script decides about a work order, with no model, and how Claude Code's answer about one is read.

Standard library only, Python 3.9+. Order files, labels.json, notes and the answer are untrusted.
"""
from __future__ import annotations

import dataclasses
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import AbstractSet, Dict, List, Mapping, Optional, Sequence, Tuple

import handoff
import work_orders
from staffing import READ_ONLY

MAX_FILES = {"build": 2, "test": 1, "test-first": 1}  # entries in `allow`; a folder/** counts as one; `fix` has no limit
MIN_PARTS, MAX_PARTS = 2, 4
MAX_REASON, MAX_ADVICE = 500, 1500
MAX_PROOF, MAX_PATH = 1000, 300  # of a part
MAX_SLUG, MAX_NUMBER = 40, 99  # of a part's id
LABELS_FILE, MAX_LABELS_BYTES = "labels.json", 1 << 20
ANSWER_KEYS = ("decision", "reason", "advice", "parts")
PART_KEYS = ("title", "goal", "allow", "read", "proof")

# Sensitive work: sign-in, personal data, money. `_` and a camelCase hump are read as `-`; a space here also stands for `-`.
TERMS = (
    "sign in", "signin", "log in", "login", "oauth", "oidc", "password", "passcode", "credential", "api key", "secret",
    "access token", "auth", "authentication", "authorization", "personal data", "pii", "gdpr", "phone number",
    "dates? of birth", "home address", "payment", "invoice", "billing", "refund", "credit card", "iban", "stripe",
    "checkout", "bank account", "money",
)
SENSITIVE_RE = re.compile(  # no letter on either side; plurals too
    r"(?<![^\W\d_])(?:%s)(?:e?s)?(?![^\W\d_])" % "|".join(t.replace(" ", "[ -]") for t in TERMS), re.I)
CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")  # where "LoginForm" and "apiKey" split

# The fixed starts of the notes of contractor.py and capacity.py; test_order_rules.py ties them to both.
CANNOT_START = "the contractor says the order cannot be done as written"
PROOF_STARTS = ("the proof failed", "the new tests do not fail as tests of missing code must")
LIMIT_RE = re.compile(r"Vibe stopped at a limit \(([^()]+)\) before it finished\.")
RULES_RE = re.compile(r"\d+ (rule\(s\) of the work order|code rule\(s\)) were broken")

FENCE_RE = re.compile(r"^```json[ \t]*\r?$", re.M)
BLOCK_RE = re.compile(r"\n(.*?)\n```\s*\Z", re.S)


def _require(ok: object, why: str) -> None:
    if not ok:
        raise ValueError(why)


# ---- About an order -------------------------------------------------------------------------------


def too_large(order: work_orders.Order) -> str:
    """Why the order is too large for one try, or ""."""
    limit = MAX_FILES.get(order.kind)
    if limit is None or len(order.allow) <= limit:
        return ""
    return f"it allows {len(order.allow)} files, and a `{order.kind}` order may allow {limit}"


def read_labels(repo: Path) -> Dict[str, str]:
    """.handoff/labels.json as {id: level}; {} when it cannot be read."""
    folder = handoff.handoff_dir(repo)
    raw = None if folder.is_symlink() else handoff.read_own(folder / LABELS_FILE, limit=MAX_LABELS_BYTES)
    try:
        data = json.loads((raw or b"").decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    entries = data.items() if isinstance(data, dict) else ()
    return {oid: entry["level"] for oid, entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("level"), str)}


def _sensitive_words(text: str) -> List[str]:
    words = CAMEL_RE.sub("-", text).replace("_", "-")
    return list(dict.fromkeys(hit.group(0).lower() for hit in SENSITIVE_RE.finditer(words)))


def sensitive(order: work_orders.Order, level: str) -> str:
    """Why the order is sensitive work, or "": AGY's label, or a word in title, allow or proof."""
    if level == "sensitive":
        return "AGY Gemini labelled it sensitive"
    found = _sensitive_words("\n".join((order.title, *order.allow, order.proof)))
    return f'it is sensitive work: it names "{found[0]}"' if found else ""


def goal_words(order: work_orders.Order) -> List[str]:
    """The same words in the goal: shown, never decisive."""
    return _sensitive_words(order.goal)


def case(note: str) -> Tuple[str, str]:
    """Why a piece came back, and the limit: ("limit", "token_limit") or ("cannot" | "proof" | "rules" | "other", "")."""
    limit = LIMIT_RE.match(note)
    if limit:
        return "limit", limit.group(1)
    if note.startswith(CANNOT_START):
        return "cannot", ""
    if note.startswith(PROOF_STARTS):
        return "proof", ""
    return "rules" if RULES_RE.match(note) else "other", ""


def _of_the_piece(item: Mapping[str, object]) -> str:
    if item.get("kind") in READ_ONLY:
        return f"a `{item['kind']}` order is not decided about"
    if item.get("status") == "refused":
        return "the order was not valid"
    return "it was already decided about once" if item.get("of") or item.get("decision") else ""


def for_agy(item: Mapping[str, object], order: Optional[work_orders.Order], level: str, vibe_ready: bool) -> str:
    """Why AGY Gemini gets a returned piece without anyone being asked, or "": then Claude Code decides."""
    why = _of_the_piece(item)
    if why or order is None:
        return why or "its order file is not as it was"
    why = sensitive(order, level)
    if why:
        return why
    if item.get("by") != "vibe":  # Claude Code does not judge its own work
        return "the last attempt was not Vibe's"
    if not vibe_ready:
        return "Vibe is not available"
    return "" if item.get("attempts") else "no attempt was made"


def not_for_claude(item: Mapping[str, object], order: Optional[work_orders.Order], level: str) -> str:
    """Why a failed order stays with AGY Gemini, or "": then Claude Code may build it."""
    if order is None:
        return "its order file is not as it was"
    if order.kind in READ_ONLY:
        return f"a `{order.kind}` order is not handed over"
    why = sensitive(order, level) or ('it does not say `"critical": false`' if order.critical else "")
    if why:
        return why
    if item.get("by") == "claude" or item.get("builder"):
        return "Claude Code already worked on it"
    return "" if item.get("attempts") else "no attempt was made"


def kept_from_backup(policy: Mapping[str, object], order: work_orders.Order) -> bool:
    """With failed orders on, critical work is not Claude Code's by any way, the backup for an absent Vibe included."""
    return bool(policy["claude_orders_on"]) and order.kind not in READ_ONLY and order.critical


def choices(order: work_orders.Order, may_correct: bool, claude: bool = False) -> Tuple[str, ...]:
    """What Claude Code may answer."""
    split = len(order.allow) > 1 or any(entry.endswith("/**") for entry in order.allow)
    offered = (("retry", True), ("test", may_correct), ("split", split), ("claude", claude), ("agy", True))
    return tuple(word for word, ok in offered if ok)


# ---- Claude Code's answer -------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    decision: str
    reason: str
    advice: str
    parts: Tuple[dict, ...]


def _text(value: object, name: str, limit: int, keep: str = "", low: int = 1) -> str:
    ok = isinstance(value, str) and low <= len(value.strip()) and len(value) <= limit
    ok = ok and not any(c not in keep and unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in value)
    _require(ok, f'"{name}" must be {"text" if keep else "one line"} of {low} to {limit} characters')
    return value


def _is_plain(entry: str) -> bool:
    """A relative file or a folder/**, written the one plain way, so that entries compare as text."""
    base = entry[:-3] if entry.endswith("/**") else entry
    return not set(base) & set("*?[\\~") and all(part not in ("", ".", "..") for part in base.split("/"))


def _paths(value: object, name: str, low: int) -> List[str]:
    ok = isinstance(value, list) and low <= len(value) <= work_orders.MAX_PATHS
    _require(ok, f'"{name}" must be a list of {low} to {work_orders.MAX_PATHS} paths')
    return [_text(entry, name, MAX_PATH) for entry in value]


def _part(data: object) -> dict:
    _require(isinstance(data, dict) and set(data) == set(PART_KEYS), "a part needs exactly " + ", ".join(PART_KEYS))
    _text(data["title"], "title", work_orders.MAX_TITLE)
    _text(data["goal"], "goal", work_orders.MAX_GOAL, "\t\n\r")
    _require(all(map(_is_plain, _paths(data["allow"], "allow", 1))), '"allow" holds a path not written the plain way')
    _paths(data["read"], "read", 0)
    _text(data["proof"], "proof", MAX_PROOF, "\t")
    return data


def last_block(text: str) -> object:
    """What the ```json block at the end of `text` holds; ValueError says why there is none."""
    fences = list(FENCE_RE.finditer(text))
    block = BLOCK_RE.match(text, fences[-1].end()) if fences else None
    _require(block, "the answer must end with one ```json block")
    try:
        return json.loads(block.group(1))
    except RecursionError:
        raise ValueError("the block is nested too deeply") from None


def read_answer(text: str, allowed: Sequence[str]) -> Answer:
    """The decision in the last ```json block of `text`; ValueError says why there is none."""
    data = last_block(text)
    _require(isinstance(data, dict) and set(data) == set(ANSWER_KEYS), "needs exactly " + ", ".join(ANSWER_KEYS))
    decision, parts = data["decision"], data["parts"]
    _require(isinstance(decision, str) and decision in allowed, '"decision" must be one of ' + ", ".join(allowed))
    reason = _text(data["reason"], "reason", MAX_REASON)
    advice = _text(data["advice"], "advice", MAX_ADVICE, "\t\n\r", 0)
    low, high = (MIN_PARTS, MAX_PARTS) if decision == "split" else (0, 0)
    _require(isinstance(parts, list) and low <= len(parts) <= high, f'"parts" must be a list of {low} to {high} parts')
    return Answer(decision, reason, advice, tuple(map(_part, parts)))


# ---- The parts of a split order -------------------------------------------------------------------


def _covers(outer: str, inner: str) -> bool:
    return inner.startswith(outer[:-2]) if outer.endswith("/**") else inner == outer


def _shared(mine: Sequence[str], others: Sequence[str]) -> bool:
    """Whether two parts may write one path; upper and lower case count as one, as on macOS."""
    pairs = ((a.casefold(), b.casefold()) for a in mine for b in others)
    return any(_covers(a, b) or _covers(b, a) for a, b in pairs)


def _check_split(order: work_orders.Order, parts: Sequence[dict]) -> None:
    entries = [entry for part in parts for entry in part["allow"]]
    _require(all(any(_covers(old, new) for old in order.allow) for new in entries),
             "a part allows a file that the order did not")
    _require(all(any(_covers(old, new) for new in entries) for old in order.allow),
             "the parts drop a file of the order")
    for index, part in enumerate(parts):
        _require(not any(_shared(part["allow"], other["allow"]) for other in parts[index + 1:]),
                 "a file is in two parts")


def part_files(order: work_orders.Order, answer: Answer, used: AbstractSet[int]) -> Dict[str, str]:
    """{new id: order file} of a split, or ValueError. work_orders.read_orders still says whether each is valid."""
    _check_split(order, answer.parts)
    slug = order.id.partition("-")[2][:MAX_SLUG].rstrip("-")
    number = max(used, default=0)
    _require(number + len(answer.parts) <= MAX_NUMBER, "no order number is left")
    files: Dict[str, str] = {}
    for index, part in enumerate(answer.parts, 1):
        child = dataclasses.replace(order, title=part["title"], allow=tuple(part["allow"]), proof=part["proof"])
        why = too_large(child) or sensitive(child, "")
        _require(not why, f"part {index}: {why}")
        data = {"version": order.version, "kind": order.kind, **{key: part[key] for key in PART_KEYS},
                **({} if order.critical else {"critical": False})}
        files[f"{number + index:02d}-{slug}-{index}"] = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    return files
