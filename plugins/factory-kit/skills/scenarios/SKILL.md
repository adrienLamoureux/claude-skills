---
name: scenarios
description: "Write independent hidden black-box acceptance scenarios outside the repo from docs/charter.md and docs/spec.md alone. Use for /factory-kit:scenarios <repo>."
argument-hint: "<repo>"
effort: medium
---

# Scenarios (Independent Client QA)

Write hidden black-box acceptance checks into `<repo>.scenarios/<mid>/` without reading product source code or internal tests.

## Procedure

1. Read ONLY `<repo>/docs/charter.md` and `<repo>/docs/spec.md`.
2. Write stdlib-only Python scripts and `scenarios.json` (`{"version": 1, "scenarios": [{"id": "...", "title": "...", "run": "python3 ..."}]}`) into `<repo>.scenarios/<mid>/`. At most 12 scenarios: cover several requirements in one where needed.
3. Use `FACTORY_APP_URL` (for HTTP apps), `FACTORY_APP_CLI` (for CLI apps), and `FACTORY_REPO` as provided by `verify_run.py`. Never start the app's own files directly: that would run them outside their lock.
4. On failure, print one concise `SCENARIO: ...` line on what was seen, also when the script itself fails (catch its errors) — never print source code or tracebacks.
5. Compare paths only after resolving both sides (`os.path.realpath`). Demand only what `docs/spec.md` states: no sentence, name, count or order of your own.
6. Never write files inside `<repo>`.
