"""Manual end-to-end run of the dispatcher on the textkit fixture, with the real `claude`.

This spends about USD 1 of the plan allowance, so it does nothing unless asked:

    python3 -I e2e_textkit.py                    # prints what it would run, exits 2
    python3 -I e2e_textkit.py --confirm-spend [--workdir DIR]

Exit 0 only when the dispatcher status is `done` and no step key is `progressed` twice.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TRIAL = HERE.parents[4] / "prototypes" / "campaign-kit-trial" / "trial.py"
DISPATCHER = HERE / "dispatcher.py"
SLUG = "textkit-spec"
COST_USD = 1


def load_trial():
    spec = importlib.util.spec_from_file_location("trial", TRIAL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--confirm-spend", action="store_true", help="really run with the real claude")
    ap.add_argument("--workdir", help="keep the fixture here instead of a temp dir")
    args = ap.parse_args()
    cmd_tail = ["run", "<repo>", "--slug", SLUG]
    if not args.confirm_spend:
        print(f"e2e: would build the textkit fixture and run: python3 -I {DISPATCHER} {' '.join(cmd_tail)}")
        print(f"e2e: this calls the real claude and costs about USD {COST_USD}. Nothing was run.")
        print("e2e: add --confirm-spend to run it.")
        return 2
    work = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="factory-e2e-"))
    load_trial().setup(work / "run", "spec")
    repo = work / "run" / "repo"
    proc = subprocess.run([sys.executable, "-I", str(DISPATCHER), "run", str(repo), "--slug", SLUG])
    state_file = repo / ".factory" / "state.json"
    status = json.loads(state_file.read_text())["status"] if state_file.exists() else "no-state"
    runs_file = repo / ".factory" / "runs.jsonl"
    runs = [json.loads(x) for x in runs_file.read_text().splitlines() if x.strip()] if runs_file.exists() else []
    cost = sum(r.get("cost_usd") or 0 for r in runs)
    done_twice = [k for k, n in Counter(r["key"] for r in runs if r["outcome"] == "progressed").items() if n > 1]
    print(f"e2e: {status} in {len(runs)} sessions, USD {cost:.2f}")
    if done_twice:
        print(f"e2e: progressed twice: {done_twice}")
    print(f"e2e: fixture kept at {work}")
    return 0 if status == "done" and not done_twice and proc.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
