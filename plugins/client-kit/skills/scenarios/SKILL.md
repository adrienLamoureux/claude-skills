---
name: scenarios
description: "Write independent hidden black-box acceptance scenarios outside the product repo from docs/charter.md and docs/spec.md alone. Use for /client-kit:scenarios <repo>."
argument-hint: "<repo>"
effort: medium
---

# Scenarios (Independent Client QA)

Write executable, black-box acceptance checks in `<repo>.scenarios/<mid>/`. **Never read the product's source code.**

## Rules

1. Read ONLY `<repo>/docs/charter.md` and `<repo>/docs/spec.md`.
2. Check the active milestone via `python3 -I <verify-skill-dir>/scripts/client_tool.py status <repo> --json`.
3. Write stdlib-only Python scripts and `scenarios.json` into `<repo>.scenarios/<mid>/`:
   ```json
   {"version": 1, "scenarios": [{"id": "kebab-id", "title": "one-line summary", "run": "python3 check_something.py"}]}
   ```
4. Every script reads `FACTORY_REPO` and either `FACTORY_APP_CLI` (CLI apps) or `FACTORY_APP_URL` (HTTP apps) from the environment.
5. Exit `0` on pass. On failure, print concise `SCENARIO: <expected vs actual>` lines and exit `1`. Never print scenario source code or tracebacks.
6. Cover every requirement (`R1..Rn`) including at least one edge/error case. Leave `<repo>` untouched.
