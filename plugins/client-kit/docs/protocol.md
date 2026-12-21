# `.handoff/` Protocol (Client ↔ Engineering Shop)

Both `client-kit` (`claude-skills`) and `craft-kit` (`antigravity-skills`) communicate strictly through files in `<repo>/.handoff/` (git-ignored) and the repository docs below. Hidden acceptance checks live outside the repo in `<repo>.scenarios/<mid>/`.

## Three-Pool Mapping

- **Pool 1 (`claude`):** Client PM / BA / QA / Final Judge.
- **Pool 2 (`agy`, `gemini` bucket):** Engineering Shop (Orchestrator / CTO / Head Engineering & Crafters).
- **Pool 3 (`agy`, `partner` bucket):** Support & overflow pool (Claude Opus/Sonnet or future rotated partners). Separate from Pool 2; exhausting Pool 3 never blocks Pool 2. Keep AI Credit overages OFF.

## Files

| Path | Owner | Purpose |
|---|---|---|
| `docs/charter.md` | Client (human-approved) | Goal, users, non-goals, kill criteria, `json charter` block with stack & milestones |
| `docs/spec.md` | Client PM/BA (Opus) | Behavioral milestone requirements (`R1`, `R2`, ...), public interface, edge cases |
| `docs/map.md` | Script (`client_tool.py`) | Auto-generated repo map (modules, public symbols, line counts, max 150 lines) |
| `.handoff/milestone.json` | Shared state machine | Current milestone, state, round, requirements, SHA-256 tamper baseline, last verify |
| `.handoff/brief.md` | Client (`prepare` / `reject`) | Milestone brief for Gemini Engineering Shop |
| `.handoff/app.json` | Shop (`craft-kit`) | Build, start/CLI, localhost URL, ready path, and full `suite` command |
| `.handoff/delivery.md` | Shop (`craft-kit`) | Summary, requirement-to-test mapping, commands run, and ADRs |
| `.handoff/verdict.md` | Client (`accept` / `reject`) | `ACCEPTED` or `REJECTED` with observable `SCENARIO:` lines and ratchet findings |
| `.handoff/last-verify.json` | Script (`verify`) | Filtered verification report (no hidden scenario source or paths) |
| `.handoff/quality.csv` | Script (`accept`) | Per-milestone numeric quality trend |
| `<repo>.scenarios/<mid>/` | Client QA (Sonnet) | Outside the repo: `scenarios.json` + stdlib black-box scripts |

## State Machine

`spec -> scenarios -> ready-for-shop -> delivered -> accepted | rejected -> needs-user`

- On `rejected` (while `round < max_rounds`), the Shop remediates using `.handoff/verdict.md` and `.handoff/brief.md`.
- Past `max_rounds` (default 3), state becomes `needs-user` until `reopen` or manual edit.

## Invariants

- The Shop never edits `docs/charter.md`, `docs/spec.md`, pre-existing test files, or agent configs (`.claude/`, `.gemini/`, `.agents/`, `CLAUDE.md`, `GEMINI.md`, `AGENTS.md`, `.mcp.json`).
- No deploy/provisioning commands or `npx -y` / `--yes` in `app.json` or `package.json` scripts.
- Hidden scenario source code and filesystem paths are never written into `.handoff/verdict.md` or `.handoff/last-verify.json`.
