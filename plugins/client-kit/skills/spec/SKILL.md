---
name: spec
description: "Write the behavioral milestone spec (docs/spec.md), generate hidden acceptance scenarios via client-qa, and prepare the .handoff/ brief for the Antigravity Engineering Shop. Use for /client-kit:spec <repo>."
argument-hint: "<repo>"
effort: high
---

# Spec (Client PM / BA)

Produce a crisp, testable behavioral contract for the active milestone — **no internal tickets, no file-ownership lists, and no implementation micro-management**. Let the Gemini Engineering Shop own architecture and decomposition.

## Procedure

1. Run `python3 -I <verify-skill-dir>/scripts/client_tool.py status <repo>` to identify the active milestone.
2. Read `<repo>/docs/charter.md` and `<repo>/docs/map.md` (if present).
3. Write `<repo>/docs/spec.md` using `references/spec-template.md`. Include numbered behavioral requirements (`R1`, `R2`, ...), `architect_needed: true | false`, public CLI/HTTP contracts, edge cases, and non-goals.
4. Spawn the `client-qa` agent (or invoke `/client-kit:scenarios <repo>`) so hidden black-box acceptance checks are written strictly from `docs/charter.md` and `docs/spec.md` into `<repo>.scenarios/<mid>/`.
5. Run:
   `python3 -I <verify-skill-dir>/scripts/client_tool.py prepare <repo>`
   (pass `--architect` to force the `AGY-Gemini` Carbon High Architect + `AGY-Claude` Design Review stage, or `--no-architect` to skip). This validates `R1..` requirements and `scenarios.json`, commits `docs/spec.md`, snapshots the SHA-256 tamper baseline, and writes `.handoff/brief.md`.
6. Report the next actor printed by `prepare`: **`AGY-Gemini`** (Carbon High `/architect` or Neon+Helium `/craft`) or **`AGY-Claude`** (Design Review).
