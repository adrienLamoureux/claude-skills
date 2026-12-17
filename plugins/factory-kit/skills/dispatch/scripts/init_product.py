"""Check a charter and create the product repo from it (frozen contract C6).

  python3 -I init_product.py check <charter.md>
  python3 -I init_product.py init <charter.md> <dest>

Exit 0 on success, 2 with `factory: <problem>` on stderr otherwise. Standard library only.
Run the tests: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_charter.py
"""
from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gates  # noqa: E402
from charter import CHARTER_PATH, Charter, CharterError, parse_charter  # noqa: E402

GITIGNORE = "node_modules/\ndist/\nbuild/\ncdk.out/\ncoverage/\n.factory/\n__pycache__/\n*.pyc\n.DS_Store\n"
GIT_ID = ["-c", "user.name=factory-kit", "-c", "user.email=factory-kit@localhost.invalid",
          "-c", "commit.gpgsign=false"]


def run_command(dest: Path, slug: str) -> str:
    script = shlex.quote(str(HERE / "dispatcher.py"))
    return f"python3 -I {script} run {shlex.quote(str(Path(dest).resolve()))} --slug {slug} --max-steps 300"


def _nearest_existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _git(dest: Path, *args: str) -> None:
    proc = subprocess.run(["git", *GIT_ID, *args], cwd=dest, capture_output=True, text=True)
    if proc.returncode != 0:
        raise CharterError(f"git {args[0]} failed: {proc.stderr.strip()[:200]}")


def _check_dest(dest: Path) -> None:
    if dest.exists():
        if not dest.is_dir():
            raise CharterError(f"{dest} exists and is not a directory")
        if any(dest.iterdir()):
            raise CharterError(f"{dest} is not empty")
    anchor = _nearest_existing(dest.parent)
    if gates.toplevel(anchor) is not None:
        raise CharterError(f"{dest} is inside a git work tree; pick a folder outside any repo")
    own = gates.toplevel(HERE)
    if own is not None and (dest == own or own in dest.parents):
        raise CharterError(f"{dest} is inside the repo that holds factory-kit")


def init_product(charter_file: Path, dest: Path) -> Charter:
    charter_file = Path(charter_file)
    try:
        text = charter_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise CharterError(f"cannot read {charter_file}: {exc.strerror}") from None
    charter = parse_charter(text)
    dest = Path(dest).expanduser().resolve()
    _check_dest(dest)
    (dest / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(charter_file, dest / CHARTER_PATH)
    (dest / ".gitignore").write_text(GITIGNORE)
    (dest / "README.md").write_text(f"# {charter.slug}\n\nBuilt by factory-kit from docs/charter.md.\n")
    _git(dest, "init", "-q")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--no-verify", "-m", f"charter: {charter.slug}",
         "-m", f"Factory-Charter: {charter.slug}")
    return charter


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="init_product.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check", help="validate a charter file")
    check.add_argument("charter")
    init = sub.add_parser("init", help="create the product repo from a charter")
    init.add_argument("charter")
    init.add_argument("dest")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "check":
            try:
                text = Path(args.charter).read_text(encoding="utf-8")
            except OSError as exc:
                raise CharterError(f"cannot read {args.charter}: {exc.strerror}") from None
            charter = parse_charter(text)
            print(f"charter ok: {charter.slug}, {len(charter.milestones)} milestones")
        else:
            charter = init_product(Path(args.charter), Path(args.dest))
            dest = Path(args.dest).expanduser().resolve()
            print(f"product repo: {dest}")
            print(f"scenarios dir: {dest.parent}/{dest.name}.scenarios")
            print(f"run: {run_command(dest, charter.slug)}")
    except CharterError as exc:
        print(f"factory: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
