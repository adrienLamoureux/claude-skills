# `.handoff/` Protocol (`factory-kit` 1.0.0)

`factory-kit` (Client: PM / BA / Independent QA / Judge) and the external Engineering Orchestrator (e.g., `craft-kit` in `antigravity-skills`) communicate strictly through files in `<repo>/.handoff/` (git-ignored) and repository docs. Hidden acceptance checks live outside the repo in `<repo>.scenarios/<mid>/`.

## Strict Black-Box Boundary

- **Client (`Claude Code` / `factory-kit`)** owns *what* must be built and *whether* it passed: `docs/charter.md`, optional research briefs, `docs/spec.md` (`R1..Rn`), clarification answers, hidden scenarios, independent product/functional UX verification, and accept/reject verdicts.
- **Engineering Orchestrator (`agy` / `craft-kit`)** owns *who* builds it and *how*: research execution, internal architecture, design reviews, task decomposition, implementation, refactoring, technical UI/a11y checks, and pre-delivery checks.
- Client NEVER writes internal tickets, file-ownership lists, or role/model assignments into `.handoff/brief.md`, `.handoff/research-brief.md`, or `agy` prompts.

## Two-Sided Optional UX Verification (UI milestones only)

- **Engineering** runs technical UI/a11y checks (rendering, console/network errors, responsive layout, keyboard/ARIA) into `.handoff/ux-evidence/` and `.handoff/ux-review.md` before delivering.
- **Client** independently evaluates product/functional UX (user journeys, copy clarity, loading/empty/error states) during verification and never rubber-stamps `.handoff/ux-review.md`. Subjective brand/aesthetic choices escalate to the human.

## Files

| Path | Owner | Purpose |
|---|---|---|
| `docs/charter.md` | Client (approved) | Goal, non-goals, kill criteria, `json charter` block with stack & milestones |
| `docs/spec.md` | Client (PM/BA) | Behavioral requirements (`R1..Rn`), public interface, edge cases, UX journeys, non-goals |
| `docs/map.md` | Script (`factory_tool.py`) | Auto-generated repo map (modules, public symbols, line counts, max 150 lines) |
| `.handoff/milestone.json` | Shared state machine | Current milestone, state, round, requirements, `accepted_count`, tamper baseline |
| `.handoff/research-brief.md` | Client (`request-research`, optional) | Pre-spec technical research questions and guardrails |
| `.handoff/research.md` | Engineering (optional) | Verified API/dataset/pattern findings, mock strategy, open product choices |
| `.handoff/questions.md` | Engineering (optional) | Structured pushback / blockers with 2–3 concrete options |
| `.handoff/answers.md` | Client (`answer` / `dispatcher`, optional) | PM resolutions or `NEEDS-USER:` escalation |
| `.handoff/brief.md` | Client (`prepare`/`reject`/`answer`) | Purely behavioral milestone brief |
| `.handoff/app.json` | Engineering | Build, start/CLI, localhost URL, ready path, and full `suite` command |
| `.handoff/delivery.md` | Engineering | Summary, requirement-to-test mapping, commands run, optional UX/security notes |
| `.handoff/ux-evidence/` | Engineering (UI only) | Captured screenshots, console/network logs, and a11y snapshot |
| `.handoff/ux-review.md` | Engineering (UI only) | Engineering technical UI/a11y self-review (`READY` / `FIX-FIRST`) |
| `.handoff/verdict.md` | Client (`accept`/`reject`) | `ACCEPTED` or `REJECTED` with observable `SCENARIO:` lines and ratchet findings |
| `.handoff/last-verify.json` | Script (`verify`) | Filtered verification report (no hidden scenario source or paths) |
| `.handoff/quality.csv` | Script (`accept`) | Per-milestone numeric quality trend |
| `<repo>.scenarios/<mid>/` | Client (QA) | Outside the repo: `scenarios.json` + stdlib black-box scripts |

## State Machine

`[research -> research-done ->] spec -> scenarios -> ready-for-engineering <-> needs-clarification -> delivered -> accepted | rejected -> needs-user`

## Invariants

- Engineering NEVER edits `docs/charter.md`, `docs/spec.md`, pre-existing tests, protected agent configs (`.claude/`, `.gemini/`, `.agents/`, `.git/`), or `.factory/`.
- No deploy/provisioning commands or `npx -y` / `--yes` in `app.json` or `package.json`.
- Worker-writable `.handoff/` files are read with `O_NOFOLLOW | O_NONBLOCK` + regular-file checks and written with random `mkstemp` + `os.replace`.
