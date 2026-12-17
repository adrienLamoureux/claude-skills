"""Hidden scenario: a three-line file counts 3 with --lines."""
import os
import shlex
import subprocess
import sys
import tempfile

cli = shlex.split(os.environ["FACTORY_APP_CLI"])
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "in.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("one\ntwo words\nthree\n")
    proc = subprocess.run(cli + ["--lines", path], cwd=os.environ["FACTORY_REPO"], capture_output=True,
                          text=True, timeout=30)
got = proc.stdout.strip()
if proc.returncode != 0 or got != "3":
    print(f"SCENARIO: expected 3, got {got!r}")
    sys.exit(1)
