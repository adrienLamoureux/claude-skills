"""Manual end-to-end run of the dispatcher on the textkit fixture, with the real `claude`.

This spends about USD 1 of the plan allowance, so it does nothing unless asked:

    python3 -I e2e_textkit.py                    # prints what it would run, exits 2
    python3 -I e2e_textkit.py --confirm-spend [--workdir DIR]

Exit 0 only when the dispatcher status is `done`, every ticket is done and no step key is
`progressed` twice. The hidden cases live outside the product repo and run after the dispatcher ends.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fixture  # noqa: E402

DISPATCHER = HERE / "dispatcher.py"
ACCEPTANCE = fixture.FIXTURE / "acceptance"
SLUG = "textkit"
COST_USD = 1
BASELINE = "USD 0.92-1.11"
SPEC_TOTAL, GUARD_TOTAL, HIDDEN_TOTAL = 48, 7, 36


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def passed(start: str, cwd: Path, pythonpath: Path | None = None) -> int:
    """Number of passing tests of `python3 -m unittest discover -s <start>`."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if pythonpath:
        env["PYTHONPATH"] = str(pythonpath)
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", start], cwd=cwd, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    ran = re.search(r"^Ran (\d+) test", proc.stdout, re.M)
    bad = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", proc.stdout))
    return max(int(ran.group(1)) - bad, 0) if ran else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--confirm-spend", action="store_true", help="really run with the real claude")
    ap.add_argument("--workdir", help="keep the fixture here instead of a temp dir")
    args = ap.parse_args()
    if not args.confirm_spend:
        print(f"e2e: would build the textkit fixture and run: python3 -I {DISPATCHER} run <repo> --slug {SLUG} "
              f"--tickets {fixture.tickets_file()}")
        print(f"e2e: this calls the real claude and costs about USD {COST_USD}. Nothing was run.")
        print("e2e: add --confirm-spend to run it.")
        return 2
    work = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="factory-e2e-"))
    repo = fixture.make_product(work / "repo")
    hidden = work / "acceptance"
    shutil.copytree(ACCEPTANCE, hidden, ignore=shutil.ignore_patterns("__pycache__"))
    proc = subprocess.run([sys.executable, "-I", str(DISPATCHER), "run", str(repo), "--slug", SLUG,
                           "--tickets", str(fixture.tickets_file())])
    state_dir = repo / ".factory"
    state_file = state_dir / "state.json"
    status = json.loads(state_file.read_text())["status"] if state_file.exists() else "no-state"
    runs = read_jsonl(state_dir / "runs.jsonl")
    store_file = state_dir / "tickets.json"
    tickets = json.loads(store_file.read_text())["tickets"] if store_file.exists() else []
    cost = sum(r.get("cost_usd") or 0 for r in runs)
    done_twice = [k for k, n in Counter(r["key"] for r in runs if r["outcome"] == "progressed").items() if n > 1]
    print(f"e2e: {status} in {len(runs)} sessions, USD {cost:.4f}")
    for t in tickets:
        mine = [r for r in runs if r["ticket"] == t["id"]]
        models = [r["model"] for r in mine]
        usd = sum(r.get("cost_usd") or 0 for r in mine)
        print(f"e2e: {t['id']}: {t['state']}, {len(mine)} sessions, models {models}, USD {usd:.4f}")
    spec = passed("spec", repo)
    guard = passed("tests", repo)
    hid = passed(str(hidden), work, pythonpath=repo)
    print(f"e2e: spec {spec}/{SPEC_TOTAL}, guard {guard}/{GUARD_TOTAL}, hidden {hid}/{HIDDEN_TOTAL}")
    print(f"e2e: earlier measured baseline {BASELINE} per run")
    if done_twice:
        print(f"e2e: progressed twice: {done_twice}")
    print(f"e2e: fixture kept at {work}")
    ok = (status == "done" and bool(tickets) and all(t["state"] == "done" for t in tickets)
          and not done_twice and proc.returncode == 0)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
