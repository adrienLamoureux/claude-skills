"""Campaign driver: turns `campaign_tool.py next` into one headless step at a time.

Run its tests with:
    python3 -I plugins/factory-kit/skills/dispatch/scripts/test_driver_campaign.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

DEFAULT_PLUGIN_DIR = Path(__file__).resolve().parents[4] / "campaign-kit"

SKILL_FOR = {"execute": "execute", "check": "execute", "review": "review",
             "report": "review", "plan-round": "review"}
HEADLESS = ("Headless run under the factory-kit dispatcher: nobody can answer questions, so use the "
            "defaults and do not ask. The brief is approved and autonomy is unattended. Do this one "
            "step only, then stop: the dispatcher starts the next step in a new session.")
STEP_BUDGETS = {"execute": 2.0, "check": 1.0, "review": 2.0, "report": 2.0, "plan-round": 2.0}
DEFAULT_BUDGET = 1.0
MODEL = "sonnet"
USER_STEPS = {"interview", "approve-brief"}
MAX_APPROVALS = 3

# From prototypes/campaign-kit-trial/trial.py (TOOLS); {tool} is the campaign_tool path.
DEFAULT_TOOLS = ",".join([
    "Read", "Grep", "Glob", "Task", "Agent", "Skill",
    "Write(textkit/**)", "Edit(textkit/**)", "Write(tests/**)", "Edit(tests/**)",
    "Write(.campaign-kit/**)", "Edit(.campaign-kit/**)",
    "Bash(python3 tools/score.py:*)", "Bash(python3 tools/accept.py:*)", "Bash(python3 -m unittest:*)",
    "Bash(python3 {tool}:*)",
    "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)",
    "Bash(git rev-parse:*)", "Bash(git ls-files:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(mv:*)",
])


class DriverError(Exception):
    pass


@dataclass
class Step:
    key: str
    name: str
    prompt: str
    model: str
    budget_usd: float
    timeout_s: int
    needs_user: bool
    final: bool
    token: str
    raw: dict


class CampaignDriver:
    def __init__(self, repo: Path, slug: str, plugin_dir: Path = DEFAULT_PLUGIN_DIR, *,
                 budget_usd: float | None = None, timeout_s: int = 1800,
                 allowed_tools: str | None = None) -> None:
        self.repo = Path(repo)
        self.slug = slug
        self.plugin_dir = Path(plugin_dir)
        self.budget_usd = budget_usd
        self.timeout_s = timeout_s
        self.tool = (self.plugin_dir / "skills" / "campaign" / "scripts" / "campaign_tool.py").resolve()
        self.allowed_tools = allowed_tools if allowed_tools is not None else DEFAULT_TOOLS.format(tool=self.tool)
        self.rel_dir = f".campaign-kit/{slug}"
        self.run_dir = self.repo / ".campaign-kit" / slug

    def _tool(self, *args: str) -> dict:
        if not self.tool.is_file():
            raise DriverError(f"campaign tool not found: {self.tool}")
        proc = subprocess.run([sys.executable, "-I", str(self.tool), *args], cwd=self.repo,
                              capture_output=True, text=True)
        if proc.returncode:
            raise DriverError(f"campaign_tool {args[0]} exited {proc.returncode}: {proc.stderr.strip()}")
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise DriverError(f"campaign_tool {args[0]} gave non-JSON output: "
                              f"{proc.stdout[:200]!r} {proc.stderr.strip()}") from None
        if not isinstance(data, dict):
            raise DriverError(f"campaign_tool {args[0]} gave non-object JSON")
        return data

    def next_step(self) -> Step:
        raw = self._tool("next", self.rel_dir)
        for _ in range(MAX_APPROVALS):
            if raw.get("step") != "approve-round" or raw.get("needs_user") is True:
                break
            self._tool("approve", self.rel_dir, "round", str(raw.get("round")))
            raw = self._tool("next", self.rel_dir)
        else:
            if raw.get("step") == "approve-round" and raw.get("needs_user") is not True:
                raise DriverError(f"round still unapproved after {MAX_APPROVALS} approvals")
        name = str(raw.get("step", ""))
        if not name:
            raise DriverError(f"campaign_tool next gave no step: {raw}")
        needs_user = raw.get("needs_user") is True or name in USER_STEPS
        final = name == "done"
        key = f"{name}:{raw['round']}" if "round" in raw else name
        prompt = "" if needs_user or final else (
            f"/campaign-kit:{SKILL_FOR.get(name, 'campaign')} {self.slug}\n\n{HEADLESS}")
        budget = self.budget_usd if self.budget_usd is not None else STEP_BUDGETS.get(name, DEFAULT_BUDGET)
        return Step(key=key, name=name, prompt=prompt, model=MODEL, budget_usd=budget,
                    timeout_s=self.timeout_s, needs_user=needs_user, final=final,
                    token=json.dumps(raw, sort_keys=True), raw=raw)

    def extra_args(self, backend: str) -> list[str]:
        if backend != "claude":
            return []
        return ["--plugin-dir", str(self.plugin_dir), "--setting-sources", "project,local",
                "--permission-mode", "dontAsk", "--allowedTools", self.allowed_tools]

    def snapshot(self) -> list[str]:
        if not self.run_dir.is_dir():
            return []
        return sorted(str(p.relative_to(self.run_dir)) for p in self.run_dir.rglob("*")
                      if p.is_file() and "__pycache__" not in p.parts)

    def quarantine(self, before: list[str], dest: Path) -> list[str]:
        keep = set(before)
        moved = []
        for rel in self.snapshot():
            if rel in keep:
                continue
            target = Path(dest) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(self.run_dir / rel), str(target))
            moved.append(rel)
        return moved
