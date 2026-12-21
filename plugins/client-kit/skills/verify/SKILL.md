---
name: verify
description: "Verify a Gemini Engineering Shop delivery (tamper check, quality ratchets, suite, hidden scenarios) and accept or reject the milestone. Also runs the shop_loop.py outer loop. Use for /client-kit:verify <repo>."
argument-hint: "<repo>"
effort: high
---

# Verify & Judge (Client)

Evaluate the Engineering Shop's milestone delivery objectively, without inspecting hidden scenario source into the verdict.

## Interactive Procedure

1. Run deterministic verification:
   `python3 -I scripts/client_tool.py verify <repo>`
2. Read `<repo>/.handoff/last-verify.json`, `<repo>/.handoff/delivery.md`, and `<repo>/docs/map.md` (if present).
3. If `verify` exited `0`, the tree is clean, and `delivery.md` matches `docs/spec.md`:
   `python3 -I scripts/client_tool.py accept <repo> --note "<brief summary>"`
   This regenerates `docs/map.md`, appends `.handoff/quality.csv`, writes `ACCEPTED` in `.handoff/verdict.md`, commits with `Client-Accepted: <mid>`, and advances to the next milestone.
4. Otherwise, write concise actionable feedback to `<repo>/.handoff/verdict.md` using ONLY observable `SCENARIO:` failure lines, tamper violations, ratchet violations, and spec gaps (never leak scenario source code or paths), then run:
   `python3 -I scripts/client_tool.py reject <repo> --verdict-file <repo>/.handoff/verdict.md`
   Or pass `--reason "<summary>"` to auto-generate the verdict from `last-verify.json`.

## Outer Loop (`shop_loop.py`)

- Interactive handoff mode (default):
  `python3 -I scripts/shop_loop.py <repo> --mode interactive`
- Headless mode (requires verified `agy` isolation wrapper + separate `AGY-Gemini` / `AGY-Claude` quota checks):
  `python3 -I scripts/shop_loop.py <repo> --mode headless --worker-wrapper "<sandbox-or-user-cmd>" [--agy-model MODEL] [--agy-fallback-model MODEL] [--architect-model MODEL] [--review-model PARTNER_MODEL]`

Migrating an existing `factory-kit` repo: see `<plugin-root>/docs/portage.md` and `python3 -I scripts/client_tool.py migrate <repo>`.
