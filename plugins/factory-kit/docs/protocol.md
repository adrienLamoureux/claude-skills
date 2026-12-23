# `.handoff/` Protocol (`factory-kit` 1.0.2)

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
| `.handoff/milestone.json` | Copy for Engineering, which may change only `state` | Current milestone, state, round, requirements, `accepted_count`, tamper baseline |
| `.factory/record.json` | Client, private | The record that counts; `.handoff/milestone.json` is written from it |
| `.handoff/research-brief.md` | Client (`request-research`, optional) | Pre-spec technical research questions and guardrails |
| `.handoff/research.md` | Engineering (optional) | Verified API/dataset/pattern findings, mock strategy, open product choices |
| `.handoff/questions.md` | Engineering (optional) | Structured pushback / blockers with 2–3 concrete options |
| `.handoff/answers.md` | Client (`answer` / `dispatcher`, optional) | PM resolutions or `NEEDS-USER:` escalation; renamed `answers-<mid>.md` when that milestone is accepted |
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

- Engineering only asks for a state: `research -> research-done | needs-clarification`, and `ready-for-engineering | rejected -> delivered | needs-clarification`. The Client ignores every other edit to `.handoff/milestone.json` (accepting a milestone, rounds, baseline, last verify), logs `record-restored`, and writes its own record back. To change a milestone by hand, use `factory_tool.py` or `dispatcher.py reset`, not that file.
- Engineering NEVER edits `docs/charter.md`, `docs/spec.md`, pre-existing tests, protected agent configs (`.claude/`, `.gemini/`, `.agents/`, `.git/`), or `.factory/`.
- No deploy/provisioning commands or `npx -y` / `--yes` in `app.json` or `package.json`.
- Worker-writable `.handoff/` files are read with `O_NOFOLLOW | O_NONBLOCK` + regular-file checks and written with random `mkstemp` + `os.replace`.

## Runtime Isolation (`agy_guard.py`)

In headless mode on macOS, `dispatcher.py` runs `agy` inside a fail-closed Seatbelt (`sandbox-exec`) profile generated by `agy_guard.py` and only enables unattended Turbo flags (`--dangerously-skip-permissions --mode auto`) when that sandbox (or an explicit `--worker-wrapper`) is active.

- **Blocked (read & write):** `<repo>.scenarios/`, `<repo>/.factory/`, `<repo>.logs`, unrelated projects under `$HOME`, browser data, iCloud/CloudStorage, `~/.claude`, `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.config/gcloud`, `~/.netrc`, `~/.codex`, `~/.vibe`, and `/System/Volumes/Data` aliases for `$HOME` and denied paths. Escape helpers (`launchctl`, `open`, `osascript`, `at`, `batch`, `crontab`), `appleevent-send`, `lsopen`, `job-creation`, and moving pinned parent directories are also denied.
- **Accessible:** `<repo>` (read/write, including commits and branches such as `factory/<mid>`), `~/.gemini` (read; write only for `agy`'s own state, see below), temp dirs and `/dev`, `~/Library` and `~/Applications` (read-only for toolchains, minus sensitive paths above), and `~/Library/Keychains` (read-only, write-denied for `agy` OAuth).
- **Git settings are read-only:** `.git/config*`, `.git/hooks`, `commondir`, submodule folders and any nested `.git`. Git starts programs named there, and the Client runs git outside the lock. So `git config`, `git worktree add`, `git submodule add` and branch tracking fail for Engineering. The Client's own git calls also switch off `core.fsmonitor`, hooks, commit signing and submodules.
- **Antigravity settings are read-only:** in `~/.gemini`, `agy` writes only `antigravity-cli/{brain,cache,conversations,crashes,implicit,log,media_cas,presence,scratch}` and its summary, log and id files. MCP servers, plugins, skills, settings and helper programs stay as you left them, because your own unlocked `agy` loads them later. Install or update plugins such as craft-kit yourself, outside a run. The desktop app's folder (`~/.gemini/antigravity`) is not readable.
- **The product's build, tests and app run locked too:** `/verify` and the dispatcher start `build`, `suite`, `start` and `cli` from `.handoff/app.json` in a stricter lock (no `~/.gemini`, no Keychains) without your credentials. Hidden checks get `FACTORY_APP_CLI` as a script that applies that lock; they must not start the app's files directly. If the lock cannot be prepared on macOS, nothing runs. On other systems, or with `--no-agy-sandbox` (`factory_tool.py verify --no-sandbox`), they run without a lock. With `--worker-wrapper`, that wrapper is the lock, and it must keep the git settings above read-only itself.
- **Client sessions:** each `claude -p` step can only read and write files (no shell), and writes only its own: `docs/spec.md`, the milestone's scenarios folder, or `.handoff/answers.md` plus the spec. It loads no project settings or hooks.
- **Canary gate:** before the first headless run against a repo/profile/version fingerprint, run `agy_guard.py canary <repo>`. `dispatcher.py` refuses to start `agy` if the free probe fails or the canary record is missing (unless `--skip-canary` or `--no-agy-sandbox` is passed).
