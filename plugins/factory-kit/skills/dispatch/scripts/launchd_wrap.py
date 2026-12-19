#!/usr/bin/env python3
"""launchd entry for a factory run: runs the dispatcher and removes the agent once the run is done.

  python3 -I launchd_wrap.py <repo> --slug <slug> [--dispatcher PATH] -- <run flags...>

Runs `dispatcher.py run <repo> --slug <slug> <flags>`, forwards SIGTERM/SIGINT/SIGHUP to it as
SIGTERM and exits with its exit code (128 + N when killed by signal N), so launchd's KeepAlive
rule sees the dispatcher's own code. When the dispatcher exits 0 with status "done", the plist is
deleted and the agent booted out (last, result ignored). Any other exit, `paused` included, keeps
the plist and the agent: `launchd.py resume` starts a paused run again. Writes nothing else.
"""
from __future__ import annotations

import argparse
import signal
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from launchd_common import (SLUG_RE, label_for, plist_path, read_state, run_launchctl,  # noqa: E402
                            service, utc_iso)

FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="launchd_wrap.py", description=__doc__.splitlines()[0])
    p.add_argument("repo", type=Path)
    p.add_argument("--slug", required=True)
    p.add_argument("--dispatcher", type=Path, default=HERE / "dispatcher.py")
    return p


def run_child(cmd: list[str]) -> int:
    child: subprocess.Popen | None = None
    pending = False

    def forward(signum: int, frame: object) -> None:
        nonlocal pending
        if child is None:
            pending = True
            return
        try:
            child.send_signal(signal.SIGTERM)
        except OSError:
            pass

    for sig in FORWARDED:
        signal.signal(sig, forward)
    child = subprocess.Popen(cmd)
    if pending:
        forward(signal.SIGTERM, None)
    rc = child.wait()
    return 128 - rc if rc < 0 else rc


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    flags: list[str] = []
    if "--" in args:
        cut = args.index("--")
        args, flags = args[:cut], args[cut + 1:]
    ns = build_parser().parse_args(args)
    if not SLUG_RE.match(ns.slug):
        sys.stderr.write(f"launchd_wrap: bad slug {ns.slug!r}\n")
        return 2
    repo = ns.repo
    label = label_for(ns.slug)
    rc = run_child([sys.executable, "-I", str(ns.dispatcher), "run", str(repo),
                    "--slug", ns.slug, *flags])
    if rc == 0 and read_state(repo).get("status") == "done":
        print(f"{utc_iso()} factory {ns.slug}: run done, removing launchd agent {label}",
              flush=True)
        try:
            plist_path(label).unlink(missing_ok=True)
        except OSError:
            pass
        run_launchctl("bootout", service(label))
    return rc


if __name__ == "__main__":
    sys.exit(main())
