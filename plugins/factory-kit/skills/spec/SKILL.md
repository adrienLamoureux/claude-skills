---
name: spec
description: "Write the behavioral milestone spec (docs/spec.md), optionally triggering a pre-spec research spike first, generate hidden acceptance scenarios via factory-qa, and prepare the .handoff/ brief for the Engineering Orchestrator. Use for /factory-kit:spec <repo>."
argument-hint: "<repo>"
effort: high
---

# Spec (Client PM / BA)

Produce a crisp, testable behavioral contract for the active milestone — **no internal tickets, no file-ownership lists, and no assumptions about Engineering roles, models, or internal stages**. The Engineering Orchestrator owns all implementation decisions.

## Procedure

1. Run `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py status <repo>` to identify the active milestone.
2. Read `<repo>/docs/charter.md`, `<repo>/docs/map.md` (if present), and `<repo>/.handoff/research.md` (if present).
3. If the milestone depends on unverified 3rd-party APIs, datasets, or external constraints and `.handoff/research.md` does not exist yet, request a pre-spec research spike first and stop:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py request-research <repo> --brief-file <brief.md>`
   **A fix milestone** (`kind` `fix` in `status --json`, added by `factory_tool.py add-fix`) only repairs faults of the milestone it names: read `<repo>.logs/fixes/<mid>.md`, write at least one requirement per fault, add nothing else, and say so where a requirement changes what an earlier spec asked.
4. Write `<repo>/docs/spec.md` using `references/spec-template.md`. Include numbered behavioral requirements (`R1`, `R2`, ...), public CLI/HTTP contracts, edge cases, optional UX journeys (UI milestones only), and non-goals. Ground requirements in `.handoff/research.md` when present. Mark each choice you made where the charter is silent with `Assumption:`.
5. Spawn the `factory-qa` agent (or invoke `/factory-kit:scenarios <repo>`) so hidden black-box acceptance checks are written strictly from `docs/charter.md` and `docs/spec.md` into `<repo>.scenarios/<mid>/`.
   **Test the checks.** A run does this itself (with the product's `autonomy` switch on). By hand, with the switch on, a fresh helper on Opus does it before `prepare`: do the scripts run, do they compare resolved paths, does the spec state every sentence, name, count and order they demand. It corrects a check only to match the spec, keeps every scenario and never asks less; you do not read the checks.
6. Run `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py prepare <repo>`. This validates `R1..` requirements and `scenarios.json`, commits `docs/spec.md`, snapshots the SHA-256 tamper baseline, writes `.handoff/brief.md`, and sets state to `ready-for-engineering`.
7. Report that the milestone is `ready-for-engineering` and hand off to the Engineering Orchestrator (or run `dispatcher.py run <repo>`).
