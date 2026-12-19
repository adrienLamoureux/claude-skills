"""Hidden-scenario store: where scenarios live, their manifest, and the app block.

Scenarios are written by a session that never sees the code and live outside the
product repo, in `<root>/<milestone>/`. This module only reads and validates them.

Run command (self-check is in the test file):
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_verify.py
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

MAX_SCENARIOS = 12
MAX_TITLE_CHARS = 200
SCENARIO_TIMEOUT_S = 60
MANIFEST = "scenarios.json"
SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".sh")
APP_KINDS = ("http", "cli")
MAX_READY_TIMEOUT_S = 300
DEFAULT_READY_TIMEOUT_S = 60
LOCAL_HOSTS = ("127.0.0.1", "localhost")

ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
APP_FENCE = re.compile(r"^```json factory-app[ \t]*\n(.*?)^```[ \t]*$", re.S | re.M)


class ScenarioError(Exception):
    pass


@dataclass
class Scenario:
    id: str
    title: str
    run: str


@dataclass
class App:
    kind: str
    cli: str
    start: str
    build: str
    url: str
    ready: str
    ready_timeout_s: float
    suite: str = ""


def scenarios_root(repo: Path, explicit: str | None) -> Path:
    """The scenarios directory: `explicit`, else `<repo parent>/<repo name>.scenarios`."""
    repo = Path(repo).resolve()
    if explicit:
        root = Path(explicit).expanduser().resolve()
    else:
        root = repo.parent / f"{repo.name}.scenarios"
    if root == repo or repo in root.parents:
        raise ValueError(f"scenarios dir {root} is inside the repo {repo}")
    return root


def load_manifest(mdir: Path) -> list[Scenario]:
    """Read and validate `<mdir>/scenarios.json`."""
    mdir = Path(mdir)
    path = mdir / MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ScenarioError(f"{MANIFEST} is missing") from None
    except (OSError, ValueError) as exc:
        raise ScenarioError(f"{MANIFEST} is not readable JSON: {exc}") from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ScenarioError(f'{MANIFEST}: expected an object with "version": 1')
    raw = data.get("scenarios")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SCENARIOS:
        raise ScenarioError(f'{MANIFEST}: "scenarios" must be a list of 1..{MAX_SCENARIOS} entries')
    out: list[Scenario] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        where = f"{MANIFEST}: scenario {i + 1}"
        if not isinstance(entry, dict):
            raise ScenarioError(f"{where} is not an object")
        sid, title, run = entry.get("id"), entry.get("title"), entry.get("run")
        if not isinstance(sid, str) or not ID_RE.match(sid):
            raise ScenarioError(f"{where}: id must be kebab-case, got {sid!r}")
        if sid in seen:
            raise ScenarioError(f"{where}: duplicate id {sid}")
        seen.add(sid)
        if not isinstance(title, str) or not title.strip() or "\n" in title or "\r" in title:
            raise ScenarioError(f"{where} ({sid}): title must be one non-empty line")
        if len(title.strip()) > MAX_TITLE_CHARS:
            raise ScenarioError(f"{where} ({sid}): title is over {MAX_TITLE_CHARS} characters")
        if not isinstance(run, str) or not run.strip():
            raise ScenarioError(f"{where} ({sid}): run must be a non-empty string")
        _check_run(mdir, sid, run)
        out.append(Scenario(sid, title.strip(), run))
    return out


def _check_run(mdir: Path, sid: str, run: str) -> None:
    try:
        words = shlex.split(run)
    except ValueError as exc:
        raise ScenarioError(f"{MANIFEST}: {sid}: run is not splittable: {exc}") from None
    if not words:
        raise ScenarioError(f"{MANIFEST}: {sid}: run is empty")
    base = mdir.resolve()
    for word in words:
        if not word.endswith(SCRIPT_SUFFIXES):
            continue
        if ".." in Path(word).parts or Path(word).is_absolute():
            raise ScenarioError(f"{MANIFEST}: {sid}: script {word} must stay inside the scenarios folder")
        target = (base / word).resolve()
        if base not in target.parents or not target.is_file():
            raise ScenarioError(f"{MANIFEST}: {sid}: script {word} does not exist")


def parse_app(architecture_text: str) -> App:
    """The one ```json factory-app block of docs/architecture.md."""
    blocks = APP_FENCE.findall(architecture_text)
    if len(blocks) != 1:
        raise ScenarioError(f"architecture.md needs exactly one json factory-app block, found {len(blocks)}")
    try:
        data = json.loads(blocks[0])
    except ValueError as exc:
        raise ScenarioError(f"factory-app block is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ScenarioError("factory-app block must be a JSON object")
    kind = data.get("kind")
    if kind not in APP_KINDS:
        raise ScenarioError(f'factory-app: "kind" must be one of {", ".join(APP_KINDS)}')
    for key in ("cli", "start", "build", "url", "ready", "suite"):
        if key in data and not isinstance(data[key], str):
            raise ScenarioError(f'factory-app: "{key}" must be a string')
    suite = data.get("suite", "").strip()
    if kind == "cli":
        cli = data.get("cli", "").strip()
        if not cli:
            raise ScenarioError('factory-app: kind cli needs "cli"')
        return App("cli", cli, "", "", "", "", 0.0, suite)
    start, url = data.get("start", "").strip(), data.get("url", "").strip()
    if not start or not url:
        raise ScenarioError('factory-app: kind http needs "start" and "url"')
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        port = None
    if parsed.scheme not in ("http", "https") or parsed.hostname not in LOCAL_HOSTS or not port:
        raise ScenarioError('factory-app: "url" must be http://127.0.0.1:<port> or http://localhost:<port>')
    ready = data.get("ready", "/") or "/"
    if not ready.startswith("/"):
        raise ScenarioError('factory-app: "ready" must start with "/"')
    timeout = data.get("ready_timeout_s", DEFAULT_READY_TIMEOUT_S)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_READY_TIMEOUT_S:
        raise ScenarioError(f'factory-app: "ready_timeout_s" must be a number in (0, {MAX_READY_TIMEOUT_S}]')
    return App("http", "", start, data.get("build", "").strip(), url.rstrip("/"), ready, float(timeout), suite)
