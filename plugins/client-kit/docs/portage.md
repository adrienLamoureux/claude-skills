# Migrating from `factory-kit` (0.6/0.7) to `client-kit` + `craft-kit`

This guide moves an existing `factory-kit` product repository (for example `whisk-next`) to the 3-pool **Client ↔ Antigravity Engineering Shop** workflow without deleting or modifying `.factory/`.

## What Carries Over Unchanged

- `docs/charter.md` (same `json charter` block: `version`, `slug`, `stack`, `milestones`)
- `<repo>.scenarios/m1..mK/` (hidden acceptance checks already outside the repo)
- Existing git history and passing regression tests

## What Changes

| `factory-kit` 0.6/0.7 | `client-kit` + `craft-kit` (3-pool) |
|---|---|
| `tickets.json` + `owns` + `max_lines` + `trim` + `outside` + `first-judge` | Behavioral `docs/spec.md` (`R1..Rn`) — Antigravity Orchestrator owns architecture and decomposition |
| Per-CLI `sandbox-exec` / Codex globs per micro-ticket | One milestone branch (`shop/<mid>`) + tamper/ratchet gates + optional OS user/container wrapper for headless runs |
| Pool 1 Claude builds or judges most steps | **`Claude Code`:** PM/BA/QA/Final Judge · **`AGY-Gemini`:** Carbon Architect + Neon/Helium Crafters · **`AGY-Claude`:** Engineering Staff Reviewer (Design Review, side review, arch health check) |

## Migration Steps

1. Run the non-destructive migration command:
   ```bash
   python3 -I <verify-skill-dir>/scripts/client_tool.py migrate <repo>
   ```
   This reads `docs/charter.md` and `.factory/milestones.json` (read-only), initializes `.handoff/milestone.json`, preserves every `done` milestone as `accepted`, and sets the first unfinished milestone to `spec`.
2. Write or refresh `docs/spec.md` for the next unfinished milestone via `/client-kit:spec <repo>`, generate hidden checks via `client-qa`, and run `client_tool.py prepare <repo>`.
3. Open `<repo>` in Antigravity (Orchestrator mode) and run `/craft` (from `antigravity-skills/plugins/craft-kit`), or run `shop_loop.py <repo> --mode headless`.
4. Verify and accept/reject via `/client-kit:verify <repo>`.

## Safety Primitives Ported from 0.7.0

Both `client-kit` (`handoff.py`) and `craft-kit` (`craft_check.py`) enforce 0.7.0's hostile-folder rule: worker-writable `.handoff/` files are read with `O_NOFOLLOW | O_NONBLOCK` + regular-file verification (no symlink following, no FIFO pipe hangs), and atomic writes use random `mkstemp` filenames instead of predictable `.tmp` names.
