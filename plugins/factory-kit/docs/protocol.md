# `.handoff/` Protocol (`factory-kit` 1.0.0)

`factory-kit` (Client: PM / BA / Independent QA / Judge) and the external Engineering Orchestrator (e.g., `craft-kit` in `antigravity-skills`) communicate strictly through files in `<repo>/.handoff/` (git-ignored) and repository docs. Hidden acceptance checks live outside the repo in `<repo>.scenarios/<mid>/`.

## Strict Black-Box Boundary

- **Client (`Claude Code` / `factory-kit`)** owns *what* must be built and *whether* it passed: `docs/charter.md`, `docs/spec.md` (`R1..Rn`), hidden scenarios, verification, and accept/reject verdicts.
- **Engineering Orchestrator (`agy` / `craft-kit`)** owns *who* builds it and *how*: internal architecture, design reviews, task decomposition, implementation, refactoring, and pre-delivery checks.
- Client NEVER writes internal tickets, file-ownership lists, or role/model assignments into `.handoff/brief.md` or `agy` prompts.

## Files

| Path | Owner | Purpose |
|---|---|---|
| `docs/charter.md` | Client (approved) | Goal, non-goals, kill criteria, `json charter` block with stack & milestones |
| `docs/spec.md` | Client (PM/BA) | Behavioral requirements (`R1..Rn`), public interface, edge cases, non-goals |
| `docs/map.md` | Script (`factory_tool.py`) | Auto-generated repo map (modules, public symbols, line counts, max 150 lines) |
| `.handoff/milestone.json` | Shared state machine | Current milestone, state, round, requirements, `accepted_count`, tamper baseline |
| `.handoff/brief.md` | Client (`prepare`/`reject`) | Purely behavioral milestone brief |
| `.handoff/app.json` | Engineering | Build, start/CLI, localhost URL, ready path, and full `suite` command |
| `.handoff/delivery.md` | Engineering | Summary, requirement-to-test mapping, commands run |
| `.handoff/verdict.md` | Client (`accept`/`reject`) | `ACCEPTED` or `REJECTED` with observable `SCENARIO:` lines and ratchet findings |
| `.handoff/last-verify.json` | Script (`verify`) | Filtered verification report (no hidden scenario source or paths) |
| `.handoff/quality.csv` | Script (`accept`) | Per-milestone numeric quality trend |
| `<repo>.scenarios/<mid>/` | Client (QA) | Outside the repo: `scenarios.json` + stdlib black-box scripts |

## State Machine

`spec -> scenarios -> ready-for-engineering -> delivered -> accepted | rejected -> needs-user`

## Invariants

- Engineering NEVER edits `docs/charter.md`, `docs/spec.md`, pre-existing tests, protected agent configs (`.claude/`, `.gemini/`, `.agents/`, `.git/`), or `.factory/`.
- No deploy/provisioning commands or `npx -y` / `--yes` in `app.json` or `package.json`.
- Worker-writable `.handoff/` files are read with `O_NOFOLLOW | O_NONBLOCK` + regular-file checks and written with random `mkstemp` + `os.replace`.
