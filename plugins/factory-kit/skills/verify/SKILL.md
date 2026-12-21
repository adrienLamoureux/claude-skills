---
name: verify
description: "Verify an Engineering Orchestrator delivery (tamper check, quality ratchets, suite, hidden scenarios, and optional product/functional UX review on UI milestones) and accept or reject the milestone. Use for /factory-kit:verify <repo>."
argument-hint: "<repo>"
effort: high
---

# Verify & Judge (Client)

Evaluate the Engineering Orchestrator's delivery objectively without assuming how it was built or leaking hidden scenario source code.

## Procedure

1. Run deterministic verification:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py verify <repo>`
2. Read `<repo>/.handoff/last-verify.json`, `<repo>/.handoff/delivery.md`, and `<repo>/docs/map.md` (if present).
3. **Optional Product & Functional UX Review** *(UI / `web` / `react` milestones only)*:
   - Independently evaluate the delivered app's functional UX, user journeys, copy clarity, and loading/empty/error states against `docs/spec.md` (inspect `<repo>/.handoff/ux-evidence/` screenshots or the live localhost app).
   - Do **not** take Engineering's `.handoff/ux-review.md` at face value. Reject with observable UX gaps in `.handoff/verdict.md` if journeys are broken or confusing, and escalate subjective brand/aesthetic trade-offs to the human.
4. If `verify` exited `0`, the tree is clean, and `delivery.md` (plus functional UX on UI milestones) satisfies `docs/spec.md`:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py accept <repo> --note "<brief summary>"`
   This regenerates `docs/map.md`, appends `.handoff/quality.csv`, writes `ACCEPTED` in `.handoff/verdict.md`, commits with `Factory-Accepted: <mid>`, and advances to the next milestone.
5. Otherwise, write concise observable feedback to `<repo>/.handoff/verdict.md` (ONLY `SCENARIO:` failure lines, tamper violations, ratchet violations, and observable spec/UX gaps — never scenario source or paths), then run:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py reject <repo> --verdict-file <repo>/.handoff/verdict.md`
   Or pass `--reason "<summary>"` to auto-generate the verdict from `last-verify.json`.

Migrating a pre-1.0 `factory-kit` repo: see `<plugin-root>/docs/portage.md` and `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py migrate <repo>`.
