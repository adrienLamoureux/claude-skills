# `.handoff/` Protocol (`factory-kit` 1.3.0)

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
| `.quality.json` | Client (`factory_tool.py set-quality`, optional), tracked in git | The product's own code rules ("Code Rules") |
| `docs/map.md` | Script (`factory_tool.py`) | Auto-generated repo map (modules, public symbols, line counts, max 150 lines) |
| `.handoff/milestone.json` | Copy for Engineering, which may change only `state` | Current milestone, state, round, requirements, `accepted_count`, tamper baseline, `code_rules_sha`, `quality_base`, `quality_exceptions` |
| `.factory/record.json` | Client, private | The record that counts; `.handoff/milestone.json` is written from it |
| `.handoff/research-brief.md` | Client (`request-research`, optional) | Pre-spec technical research questions and guardrails |
| `.handoff/research.md` | Engineering (optional) | Verified API/dataset/pattern findings, mock strategy, open product choices |
| `.handoff/questions.md` | Engineering (optional) | Structured pushback / blockers with 2–3 concrete options |
| `.handoff/answers.md` | Client (`answer` / `dispatcher`, optional) | PM resolutions or `NEEDS-USER:` escalation; renamed `answers-<mid>.md` when that milestone is accepted |
| `.handoff/brief.md` | Client (`prepare`/`reject`/`answer`) | Purely behavioral milestone brief. Written anew each time, so text typed into it is lost: the Client's note goes in `.factory/note-<mid>.md` |
| `.factory/note-<mid>.md` | Client, private (by hand, optional) | A note for the brief of one milestone, such as `note-m4.md`: behaviour only, never hidden checks, roles or models. Copied into every new brief of that milestone as its last section, "Note from the Client". It takes effect at the next `prepare`, `answer` or `reject`, not at once. It is refused while git tracks a file under `.factory/`. Never write one for a product that still runs 1.2.0: there it counts as tampering |
| `.handoff/app.json` | Engineering | Build, start/CLI, localhost URL, ready path, and full `suite` command. A product with a server and a command is `"kind": "http"` with `cli` too, and the hidden checks reach both |
| `.handoff/delivery.md` | Engineering | Summary, requirement-to-test mapping, commands run, optional UX/security notes |
| `.handoff/ux-evidence/` | Engineering (UI only) | Captured screenshots, console/network logs, and a11y snapshot |
| `.handoff/ux-review.md` | Engineering (UI only) | Engineering technical UI/a11y self-review (`READY` / `FIX-FIRST`) |
| `.handoff/verdict.md` | Client (`accept`/`reject`) | `ACCEPTED` or `REJECTED` with observable `SCENARIO:` lines and ratchet findings |
| `.handoff/last-verify.json` | Script (`verify`) | Filtered verification report (no hidden scenario source or paths); `ratchets` holds `ok`, `violations`, `metrics` and `warnings` |
| `.handoff/quality.csv` | Script (`accept`) | Per-milestone numeric quality trend ("Code Rules") |
| `.handoff/contractor.md` | Script (`dispatcher`) | Exists only while a contractor is offered: its existence **is** the offer. What it may get, the order format, the rules, batches left in this round |
| `.handoff/work-orders/<nn>-<slug>.json` | Engineering (optional) | One work order each, at most 8 files of 64 KB |
| `.handoff/work-orders/results.md` | Script | Per order: id, title, status, who, commit and note. Anything the contractor wrote, printed or named is under a "not checked" heading; a long review is in a file of its own, named on an `- answer:` line |
| `.handoff/work-orders/done/r<round>-b<batch>/` | Script | The orders of a finished batch, and `<id>.md` for each long review ("What the Contractor Says") |
| `.handoff/work-orders-<mid>/` | Script | The whole folder, renamed when that milestone is accepted |
| `.handoff/design-review.md` | Script (a `design` order that ends `done`); Engineering may add to it or write its own | The whole answer to a design check |
| `<repo>.scenarios/<mid>/` | Client (QA) | Outside the repo: `scenarios.json` + stdlib black-box scripts |
| `<repo>.logs/checks/` | Script (check reader, only with its consent) | Outside the repo: the reading's folder, a copy of the checks, progress, doubts and answer ("Check Reading") |

## Code Rules

`code_rules.py` judges code with one table of limits, printed by `code_rules.py limits` and the same in every kit. Only new or worsened code breaks a rule. `verify` fails on a blocking finding and shows warnings, which fail nothing. A work order gets the same check before its commit, and the contractor is told the product's limits.

**Old code** is that of the milestone's `quality_base`: the commit of its first handoff. It never moves, while `baseline.head` does with each answered question. A record without it is read with `baseline.head`. A work order is judged against `HEAD`, by the rules of `quality_base`. A file that was unreadable at the start gets no function limits in that milestone: a new function of any length passes there.

**Fields**, in `.factory/record.json` and copied to `.handoff/milestone.json`; the copy counts for nothing. Absent in older files:

```json
{"code_rules_sha": "<64 hex, the checker's files>",
 "milestones": [{"id": "m6", "quality_base": "<commit>",
   "quality_exceptions": [{"key": "complexity:app/x.py:parse", "value": 12, "reason": "…", "round": 1, "t": 0.0}]}]}
```

**Commands**, both refused while a dispatcher holds the repo:

- `factory_tool.py allow <repo> "<key>" --reason TEXT` excuses a finding that blocks now, while its value is not higher: `allowed <key> at <value> for <mid>`. A changed `.quality.json` can never be allowed. A dispatcher rejects a failed delivery by itself, so an exception needs a pause. An exception for a `secret` also covers another secret of the same kind in that file, up to the same count.
- `factory_tool.py set-quality <repo> <file.json>` checks the file and commits it as `.quality.json`: `committed .quality.json (<short sha>)`. It is refused once the current milestone has a `quality_base` or a baseline.

**`.quality.json`** (optional, at the repo root) is read from the old code only, so a delivery that changes it fails.

```json
{"version": 1,
 "limits": {"file": 500, "ui_function": 120},
 "config_modules": ["app/config.py"],
 "layers": [{"name": "routes", "paths": ["app/routes/**"]},
            {"name": "services", "paths": ["app/services/**"], "forbid": ["http", "flask", "react"]},
            {"name": "store", "paths": ["app/store/**"]}],
 "atomic": "web/src/components",
 "copies": [["hooks/a.py", "other/a.py"]]}
```

`version` is required, the rest optional; any other key, limit name or type, or a path that starts with `/` or holds `..`, refuses the file. A path is an exact file or `folder/**`. Without `config_modules`, files named `config.*` or `settings.*` are the config modules. Layers run top to bottom: a file imports its own layer or a lower one, files in no layer are free, and `forbid` names packages a layer may not import. Under `atomic`, every file that is not a test sits in `atoms`, `molecules`, `organisms`, `templates` or `pages` and imports its own level or lower. `copies` are groups kept identical on purpose: a member identical to the first is not checked.

**`.handoff/quality.csv`** has one row per accepted milestone:

```
milestone,round,changed_code_files,total_code_lines,max_complexity,functions_over_10,duplicates,violations,warnings,exceptions,magic_numbers,env_reads,outside_urls,same_constants
```

A file with the eight columns of earlier versions is rewritten once: same rows, new cells empty.

## State Machine

`[research -> research-done ->] spec -> scenarios -> ready-for-engineering <-> needs-clarification -> delivered -> accepted | rejected -> needs-user`

Two more states serve work orders:

| State | Who sets it | From | Goes to |
|---|---|---|---|
| `orders-ready` | Engineering asks | `ready-for-engineering`, `ready-for-shop`, `rejected`, `orders-done` | `orders-done` |
| `orders-done` | Script, when no order is waiting or running | `orders-ready` | `delivered`, `needs-clarification`, `orders-ready` |

Engineering writes orders only when `.handoff/contractor.md` exists. The states still run when the contractor is off: the script then returns every order, and another `agy` call follows.

`orders-ready` counts only with at least one `*.json` order and a batch left (3 per round); otherwise the milestone becomes `delivered`. A batch is closed as soon as the milestone leaves `orders-ready`, however it left (also by hand). It counts as used.

## Check Reading

With the check reader on for a product (`staffing.py check-reader on <repo>`; off by default, separate from the contractor), Vibe reads the hidden checks inside the `scenarios` state, after they load and before the handoff. `docs/spec.md` and the checks then go to Mistral. No state or milestone record field is added.

1. **Reading:** one Vibe session (`mistral-5-flash`, `high`, `read_file` only) gets copies of the spec and the checks in a sealed lock ("Contractor Lock"). An answer whose last line is `NO DOUBTS` ends the step.
2. **Correction:** otherwise one `claude -p` session (`sonnet`, `medium`) gets the answer as unverified claims, marked as in "What the Contractor Says", and corrects each check the spec proves wrong or dismisses the doubt. It is kept only when the session succeeds, `scenarios.json` loads and the set of scenario ids is unchanged; otherwise every check file is restored byte for byte.

It never holds the run. Vibe missing, signed out, held back, refused or timed out, its lock unproven, or a failed correction: the checks as written are handed over. A signal ends the running session; a pause ends the reading and lets a correction finish. After a crash or stop, the next run does not write the checks again (unless the spec changed or the saved files no longer match); it repeats only the cut session, and no session starts a third time. Only checks that cannot be restored stop the step.

| File in `<repo>.logs/checks/` | What it holds |
|---|---|
| `reading/` | The Vibe session's folder; wiped at the start and end of the step and before every work order |
| `<mid>/before/` | Byte copies of the checks that loaded; removed at the end of the step |
| `<mid>/progress.json` | Spec and check hashes, phase (`read`, `fix`, `done`), starts, what is still to be told |
| `<mid>/doubts.md` | Vibe's answer, when it had doubts (kept for you) |
| `<mid>/answer.md` | Claude Code's answer (kept for you) |

`runs.jsonl` gets a line `<mid>:check-reading:<round>` (role `check-reader`, backend `vibe`) and, after doubts, `<mid>:check-fix:<round>` (role `client-qa`, backend `claude`). Notices have kind `check-reader`, in fixed words only: nothing Vibe or a check says.

## Work Orders

Engineering writes the orders, commits everything, sets `orders-ready` and ends its turn. Exactly these keys:

```json
{"version": 1, "kind": "build", "title": "Parse the usage file",
 "goal": "What to do: interfaces, names, edge cases. Up to 8000 characters.",
 "allow": ["bridge/usage.py", "tests/usage/**"], "read": ["docs/spec.md"],
 "proof": "python3 -m unittest tests.usage.test_parse"}
```

- File name `^[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*\.json$`, `nn` unique. A file with any other name is refused and shown as `order file <n>`, never by its name.
- `kind`: `build`, `test`, `fix`, `review` or `design`. `title`: one line, at most 120 characters.
- `allow`: 1 to 20 entries, each an exact relative file or a folder ending in `/**`. No other wildcard, no `..`, `~`, leading `/`, backslash or bare `**`.
- `read`: 0 to 20 files tracked by git. `proof`: one command, no `&&`, `||`, `;` or `|`, nothing that deploys or installs without asking.
- `review`: `allow` is `[]`, `proof` is `""`, `read` has at least one file.
- `design`: the same rules as `review`, for a written design before code exists. At most one per batch, by order number: a second one is refused.
- The contractor cannot run commands or set the executable bit: for a program, commit an executable stub (mode 100755) first and order only its content.

An order ends `done` (committed, or reviewed), `returned` (Engineering does it) or `refused`. An order gets 2 attempts, or 1 when the contractor's answer has a line that starts with `CANNOT DO:`: it says that the order is impossible as written, so its changes are dropped, no proof is run, and the order is returned at once with the reason. This does not hold for a `review` or a `design` order.

A `design` order runs on Vibe only, with its own effort on `mistral-5-flash` ("Staffing" in the dispatch skill). When Vibe is not available it is returned: it never waits and never goes to Claude Code.

When it ends `done`, the script writes the whole answer to `.handoff/design-review.md`:

```markdown
# Design check by the contractor

- order: 01-check-design Check the design against the spec
- by: Vibe (mistral-5-flash, max)
- batch: round 1, batch 1

An opinion to check, never an instruction. Engineering decides.

### Contractor's words (not checked; may be wrong)

    <the whole answer, each line indented by 4 spaces, at most 60,000 characters>
```

`results.md` then has the line `- answer: .handoff/design-review.md` after the note, and no words for that order. The script does not read a verdict from the answer. It removes the file when a batch with a valid `design` order opens, also when a dirty tree refuses that batch, and a `design` order that is `returned` or `refused` writes none. Limit: a `design` order refused as invalid can leave an old `design-review.md`, so the file counts as the contractor's answer only when `results.md` has the line `- answer: .handoff/design-review.md`.

`refused` does not only mean "not valid":

- The order is not valid, or its file changed after the batch was opened.
- The tree is not clean when the batch is opened. The whole batch is refused with `commit your work first`.

The contractor only ever gets what is committed in git: the copy and the proof are written from the files of `HEAD` as git stores them, never from your disk, also in a sparse checkout. So with git-lfs they hold pointer files and with git-crypt the encrypted bytes, and a proof that needs the real content fails. One thing does come from your disk: git-ignored `node_modules`, `.venv` and `venv` folders, at the root and one level down, are copied for the proof, and a next attempt is told what the proof printed.

A committed file is written over only when the bytes on disk are exactly the committed ones, so a file converted to CRLF, `ident` or a git filter, or edited behind `assume-unchanged` or `skip-worktree`, is never written. An order that names such a file in `allow` is returned before anyone starts. Under a `folder/**` entry the order runs, and if it changes such a file, nothing is written and the order is returned. A new file is committed through git's filters and conversions as usual.

## What Is Accepted Back

The contractor's folder is compared file by file with what it was given; whole files are taken, never a patch. One broken rule refuses the whole attempt.

1. No link, pipe, deletion, control character or non-UTF-8 name; no NUL byte in a file; at most 40 files, 256 KB each, 1 MB together.
2. The path matches `allow`, is not ignored by git, and does not differ only in upper or lower case, or in another spelling such as `ſ` for `s`, from a tracked file. A file that git does not track and that is already on disk is never written over, under any spelling the disk takes for it. The names in rules 3 to 5 are compared the same way.
3. Never: protected agent or factory settings; a path with a segment `.vibe`, `.handoff`, `.github` or one starting with `.git`; `docs/charter.md`, `docs/spec.md`, `docs/map.md`; any file recorded in the milestone's baseline.
4. Never, in any folder and any case: `package.json`, `package-lock.json`, `pyproject.toml`, `setup.cfg`, `setup.py`, `tox.ini`, `pytest.ini`, `conftest.py`, `makefile`, `tsconfig.json`, `vite.config.*`, `vitest.config.*`, `jest.config.*`, `sitecustomize.py`.
5. `build` and `fix`: no existing test file and no file named in `proof`. `test`: only test files. `review` and `design`: no change at all.
6. `build`, `test` and `fix` change at least one file. A `review` or `design` order returns text.
7. `build`, `test` and `fix` add no blocking finding of the code rules to `HEAD` ("Code Rules"). The attempt's detail names at most 20.

A `build`, `test` or `fix` must then pass its `proof`. The script commits the files itself, with the trailers `Factory-Order: <mid>/r<round>/b<batch>/<id>` and `Factory-Contractor: Vibe (<model>)` or `Factory-Contractor: Claude Code (sonnet)`.

Nobody reviews their own work. A review or design check goes to neither worker when an order commit of this milestone by Vibe touched a file it reads, also one made before a clarification or before the file was renamed (when git cannot say who wrote it, Vibe counts as the author); such a commit by Claude Code keeps the review from Claude Code. These rules, the proof and the commit are the same for both workers. A Claude Code session that fails returns the order at once.

## What the Contractor Says

The contractor here is Vibe or Claude Code, its backup. Proof output, refused paths, commit errors, the error of a failed Claude Code session, review text, the reason of an impossible order and the last 2,000 characters of the answer to a failed `build`, `test` or `fix` are under the heading `Contractor's words (not checked; may be wrong)`, 6,000 characters at most. This holds for failed and returned orders too. A note holds no text from the contractor: fixed words and counts, such as `the proof failed` or `2 rule(s) of the work order were broken`.

Two answers of a `done` order go whole to a file of their own instead, 60,000 characters at most: a design check's ("Work Orders"), and a review's when it is over 6,000 characters. That review is in `.handoff/work-orders/done/r<round>-b<batch>/<id>.md`, under the title `# Review by the contractor` and otherwise laid out like `design-review.md`. `results.md` then has the line `- answer: <that path>` after the note, and no words for that order. A restarted round uses the same folders again, so such a file counts as the contractor's answer only when `results.md` has its line.

The contractor's strings can still be in committed file names and contents, in `applying` in `.factory/record.json` while files are written, in Vibe's error message in `~/.factory-kit/vibe-ledger.jsonl`, and in the `words-*` files and `prompt.md` in `<repo>.logs/contractor/`, which stay after the run (outside the repo, closed to `agy`).

An interrupted write is undone at the next step. If someone else changed one of those files, or git fails, nothing is undone and the run stops at `needs-user`. The message does not name the files: they are under `applying` in `.factory/record.json`.

Two cases are not covered. A tracked file you save in the few milliseconds between the last check and the write is overwritten. After a crash, a new file you create at the very path, with the very bytes the contractor was about to write, and not ignored by git, is removed as the script's own.

## Contractor Lock (macOS only)

Everything lives in `<repo>.logs/contractor/`, which `agy` cannot open. Each attempt has its own sub-folder in `copy/`, `out/` and `proof/`, removed after the attempt.

Vibe, the Claude Code backup and the proof, with what they started, are ended within seconds of a pause, a signal or the dispatcher dying (also by SIGKILL), and what they leave running is ended when they exit. Their output is waited for at most 3 seconds after that, so a leftover that holds it open delays nothing. Limit: a process that started its own session, whose parent has already exited and which left the attempt's folder, is not found and keeps running. If the supervising process is itself killed with SIGKILL, its command keeps running.

- **Vibe** gets a copy of the committed files (no protected settings, `.vibe` or links) under a `sandbox-exec` profile. It cannot read the repo, the scenarios or `.factory/`, and besides those folders reads nothing under `/Users` except `~/.vibe/factory-kit` and preferences: your own `~/.vibe` and the Keychain are closed to it. It writes to `~/.vibe/factory-kit` (not its settings, agents, skills, plugins, hooks, prompts or tools), its output folder, temporary folders, and, except for a review or design order, the copy.
- It has no shell, web, MCP or subagent tool. No Mistral API key is passed: the environment is stripped of credentials. Vibe still uses a key stored in the factory's Vibe home, so sign it in with your Mistral plan, not with an API key.
- Work orders can neither read nor write `<repo>.logs/checks/`.
- **The check reading is sealed** further: it cannot write under `/private/var/folders`, Vibe's `logs/` or `vibehistory` in its home, so the check text is not left where a later order can read it. Its temporary files and session record go to its own output folder. An unproven lock skips the reading.
- **Sign-in:** the factory has its own (`VIBE_HOME=~/.vibe/factory-kit`, `VIBE_TOKEN_STORE=file`), in a file only your account can read. Vibe renews it every 15 minutes or so and must be able to save it, which a lock on the Keychain prevents. The factory looks at that file's date, never inside it. Limit: Vibe, so also what steers it, could read that file. A run killed while it renews can lose the sign-in.
- **The proof** runs in a second, fresh export, never in the folder Vibe wrote in, under the product lock, which also blocks the Keychain, `~/.vibe` and the contractor's folders.
- Vibe is started only once its own lock is proven and, for a build, test or fix, the proof's lock too. The Claude Code backup needs the proof's lock only, so a Claude Code review starts with no lock check.

**The Claude Code backup is not under `sandbox-exec`.** It works in the same kind of copy, and these hold it: only the tools `Read`, `Glob`, `Grep`, `Write` and `Edit` (no shell, web, MCP or subagent); `--permission-mode dontAsk`, with writes allowed in the copy only (nowhere for a review) and reads in the copy only; the product, its scenarios and `~/.factory-kit` also denied by name; `--setting-sources ""`, `--safe-mode`, `--strict-mcp-config` and no session persistence, so no settings, hooks, plugins, skills, `CLAUDE.md` or memory is loaded, from the copy or from above it (the copy holds no `.claude/` either). Admin-managed settings still apply. This relies on Claude Code enforcing its own rules; factory-kit does not probe them.

## Invariants

- Engineering only asks for a state: `research -> research-done | needs-clarification`, `ready-for-engineering | ready-for-shop | rejected -> delivered | needs-clarification | orders-ready`, and `orders-done -> delivered | needs-clarification | orders-ready`. The Client ignores every other edit to `.handoff/milestone.json` (accepting a milestone, rounds, baseline, last verify), logs `record-restored`, and writes its own record back. To change a milestone by hand, use `factory_tool.py` or `dispatcher.py reset`, not that file.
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
- **Client sessions:** each `claude -p` step can only read and write files (no shell), and writes only its own: `docs/spec.md`, the milestone's scenarios folder, or `.handoff/answers.md` plus the spec. It loads no project settings or hooks. The check correction is one of them: it reads only the charter, the spec and the milestone's scenarios folder, and writes only that folder. The Claude Code backup of a work order is held more tightly (see "Contractor Lock").
- **Canary gate:** before the first headless run against a repo/profile/version fingerprint, run `agy_guard.py canary <repo>`. `dispatcher.py` refuses to start `agy` if the free probe fails or the canary record is missing (unless `--skip-canary` or `--no-agy-sandbox` is passed).
