# `.handoff/` Protocol (Proposition B: `Claude Code` · `AGY-Gemini` · `AGY-Claude`)

`client-kit` (`claude-skills`) and `craft-kit` (`antigravity-skills`) communicate strictly through files in `<repo>/.handoff/` (git-ignored) and repository docs. Hidden acceptance checks live outside the repo in `<repo>.scenarios/<mid>/`.

## Actor Labels

- **`Claude Code`** — Anthropic's `claude` CLI / Desktop (Claude Pro bucket): Client PM / BA / Independent QA / Final Judge.
- **`AGY-Gemini`** — Google Antigravity native Gemini bucket (Google AI Pro): **Carbon High** Principal Architect + **Neon High / Helium Medium** Orchestrator Crafters.
- **`AGY-Claude`** — Google Antigravity Partner bucket (Google AI Pro, separate from `AGY-Gemini`): **Engineering Staff Reviewer** for Design Review, pre-delivery side review, and periodic architecture health checks (saving both `Claude Code` and `AGY-Gemini` tokens). Keep AI Credit overages OFF.

## Files

| Path | Owner | Purpose |
|---|---|---|
| `docs/charter.md` | `Claude Code` (approved) | Goal, non-goals, kill criteria, `json charter` block with stack & milestones |
| `docs/spec.md` | `Claude Code` (PM/BA) | Behavioral requirements (`R1..Rn`), `architect_needed: true|false`, public interface |
| `docs/architecture.md` | `AGY-Gemini` (Carbon High) | <= 100-line blueprint: module boundaries, data flow, internal contracts, test strategy |
| `docs/decisions/NNN.md` | `AGY-Gemini` (Carbon High) | Short ADR written when structural boundaries change |
| `docs/map.md` | Script (`client_tool.py`) | Auto-generated repo map (modules, public symbols, line counts, max 150 lines) |
| `.handoff/milestone.json` | Shared state machine | Current milestone, state, round, requirements, `architect_needed`, tamper baseline |
| `.handoff/brief.md` | `Claude Code` (`prepare`/`reject`) | Milestone brief naming exact actor responsibilities |
| `.handoff/design-review.md` | `AGY-Claude` | Design Review notes (`APPROVED` / `REVISE`) written right after `docs/architecture.md` |
| `.handoff/app.json` | `AGY-Gemini` (`craft-kit`) | Build, start/CLI, localhost URL, ready path, and full `suite` command |
| `.handoff/delivery.md` | `AGY-Gemini` (`craft-kit`) | Summary, requirement-to-test mapping, commands run, ADRs |
| `.handoff/verdict.md` | `Claude Code` (`accept`/`reject`) | `ACCEPTED` or `REJECTED` with observable `SCENARIO:` lines and ratchet findings |
| `.handoff/last-verify.json` | Script (`verify`) | Filtered verification report (no hidden scenario source or paths) |
| `.handoff/quality.csv` | Script (`accept`) | Per-milestone numeric quality trend |
| `<repo>.scenarios/<mid>/` | `Claude Code` (QA) | Outside the repo: `scenarios.json` + stdlib black-box scripts |

## State Machine

`spec -> scenarios -> [architect -> design-review] -> ready-for-shop -> delivered -> accepted | rejected -> needs-user`

The optional `[architect -> design-review]` stage runs deterministically when **any** of 4 triggers fires:
1. Milestone 1 (`m1`, greenfield)
2. `architect_needed: true` in `docs/spec.md`
3. Round 2+ rejection (`round >= 2`)
4. Every 3rd accepted milestone (`done_count > 0 and done_count % 3 == 0`)

## Invariants

- Neither `AGY-Gemini` nor `AGY-Claude` edits `docs/charter.md`, `docs/spec.md`, pre-existing tests, or protected agent configs.
- No deploy/provisioning commands or `npx -y` / `--yes` in `app.json` or `package.json`.
- If `AGY-Claude` has low quota or a partner model rotates out, `AGY-Gemini` is **never blocked** — Design Review skips non-blockingly with a recorded note.
- Worker-writable `.handoff/` files are read with `O_NOFOLLOW | O_NONBLOCK` + regular-file checks and written with random `mkstemp` + `os.replace`.
