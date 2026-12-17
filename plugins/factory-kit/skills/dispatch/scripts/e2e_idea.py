"""Manual end-to-end run of the factory from a charter, with the real `claude`.

This spends plan allowance (several opus planner sessions and sonnet scenario writers), so it does
nothing unless asked:

    python3 -I e2e_idea.py                       # prints what it would run, exits 2
    python3 -I e2e_idea.py --confirm-spend [--charter FILE] [--workdir DIR]

With the flag it creates the product repo from the charter, runs the dispatcher in milestone mode
(no `--tickets`) and prints the status, the milestone states and the cost from runs.jsonl.
Exit 0 only when the dispatcher status is `done` and every milestone is `done`.
Run it without AWS or other cloud credentials in the environment. It never deploys anything.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import init_product  # noqa: E402

DISPATCHER = HERE / "dispatcher.py"
DEFAULT_CHARTER = HERE.parent / "fixtures" / "idea" / "charter.md"   # computed only; the fixture slice creates it
MAX_STEPS = 300


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--confirm-spend", action="store_true", help="really run with the real claude")
    ap.add_argument("--charter", default=str(DEFAULT_CHARTER), help="charter file (default: the idea fixture)")
    ap.add_argument("--workdir", help="create the product here instead of in a temp dir")
    args = ap.parse_args(argv)
    if not args.confirm_spend:
        print(f"e2e: would create a product repo from {args.charter} and run: python3 -I {DISPATCHER} run <repo> "
              f"--slug <slug> --max-steps {MAX_STEPS}")
        print("e2e: this calls the real claude (opus planner, sonnet scenario writer, builders) and spends plan allowance. "
              "Nothing was run.")
        print("e2e: add --confirm-spend to run it, in a shell with no AWS or other cloud credentials.")
        return 2
    work = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="factory-e2e-idea-"))
    try:
        charter = init_product.init_product(Path(args.charter), work / "repo")
    except init_product.CharterError as e:
        print(f"e2e: {e}", file=sys.stderr)
        return 2
    repo = work / "repo"
    proc = subprocess.run([sys.executable, "-I", str(DISPATCHER), "run", str(repo), "--slug", charter.slug,
                           "--max-steps", str(MAX_STEPS)])
    state_dir = repo / ".factory"
    state_file = state_dir / "state.json"
    status = json.loads(state_file.read_text())["status"] if state_file.exists() else "no-state"
    ms_file = state_dir / "milestones.json"
    milestones = json.loads(ms_file.read_text())["milestones"] if ms_file.exists() else []
    runs = read_jsonl(state_dir / "runs.jsonl")
    cost = sum(r.get("cost_usd") or 0 for r in runs)
    print(f"e2e: {status} in {len(runs)} sessions, USD {cost:.4f}")
    for m in milestones:
        print(f"e2e: {m['id']}: {m['state']}, {m['verify_rounds']} verify failures, {len(m['tickets'])} tickets")
    print(f"e2e: product kept at {repo}; hidden scenarios at {repo.parent / (repo.name + '.scenarios')}")
    ok = status == "done" and bool(milestones) and all(m["state"] == "done" for m in milestones) \
        and proc.returncode == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
