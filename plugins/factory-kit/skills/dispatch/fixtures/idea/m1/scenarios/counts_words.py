"""Hidden scenario: a four-word file with a double space counts 4."""
import os
import shlex
import subprocess
import sys
import tempfile

cli = shlex.split(os.environ["FACTORY_APP_CLI"])
with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "in.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("alpha  beta gamma delta\n")
    proc = subprocess.run(cli + [path], cwd=os.environ["FACTORY_REPO"], capture_output=True, text=True,
                          timeout=30)
got = proc.stdout.strip()
if proc.returncode != 0 or got != "4":
    print(f"SCENARIO: expected 4, got {got!r}")
    sys.exit(1)
