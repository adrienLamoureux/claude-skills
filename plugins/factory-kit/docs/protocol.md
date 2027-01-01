# `.handoff/` Protocol (`factory-kit` 1.11.0)

`factory-kit` (Client: PM / BA / Independent QA / Judge) and the external Engineering Orchestrator (e.g., `craft-kit` in `antigravity-skills`) communicate strictly through files in `<repo>/.handoff/` (git-ignored) and repository docs. Hidden acceptance checks live outside the repo in `<repo>.scenarios/<mid>/`.

## Strict Black-Box Boundary

- **Client (`Claude Code` / `factory-kit`)** owns *what* must be built and *whether* it passed: `docs/charter.md`, optional research briefs, `docs/spec.md` (`R1..Rn`), clarification answers, hidden scenarios, independent product/functional UX verification, and accept/reject verdicts.
- **Engineering Orchestrator (`agy` / `craft-kit`)** owns *who* builds it and *how*: research execution, internal architecture, design reviews, task decomposition, implementation, refactoring, technical UI/a11y checks, and pre-delivery checks.
- Client NEVER writes internal tickets, file-ownership lists, or role/model assignments into `.handoff/brief.md`, `.handoff/research-brief.md`, or `agy` prompts. The one exception: the parts of a split order ("Returned Orders"), which the Client writes into `.handoff/work-orders/`; and, only with a switch of "Less work for AGY" on, the brief's last section.

## Two-Sided UX Check (UI milestones only)

- **Engineering** runs technical UI/a11y checks (rendering, console/network errors, responsive layout, keyboard/ARIA) into `.handoff/ux-evidence/` and `.handoff/ux-review.md` before delivering.
- **Client** independently evaluates product/functional UX (user journeys, copy clarity, loading/empty/error states) during verification and never rubber-stamps `.handoff/ux-review.md`. Subjective brand/aesthetic choices escalate to the human; with the product's `autonomy` switch on, the supervising session takes a default, notes it and asks at the end.

**The screen review is required** for a product whose stack has `react` or `web`, unless `screen_review` is `false` for it in `staffing.json`. A delivery that passes the script checks without one is not accepted: the run writes state `stopped` and notifies `screen-review` once per round and commit: `<mid> round <n> passed the script checks and waits for a screen review of <sha7> by Claude Code (verify skill, step 3)`. The milestone stays `delivered` and no failure is counted. A failing delivery is rejected without a review.

`factory_tool.py screen-review <repo> (--pass SUMMARY [--smaller FILE] | --faults FILE)` records it. `--smaller` (faults that do not block; checked like a faults file) is kept as `<repo>.logs/reviews/<mid>-screen-r<round>-<head8>.md` and logged as `screen-pass` ("Autonomy"). `--pass` takes one line of at most 200 characters. `--faults` takes at most 16 KB of UTF-8 text that does not name the hidden checks, and rejects the milestone with only those faults. It exits 2 and writes nothing when refused (a dispatcher holds the repo, not `delivered`, a dirty tree, no passing verify of this commit and round, or no review needed). The record is `screen_review` of the milestone in `.factory/record.json`: `{"round", "head", "state": "asked" | "passed", "summary", "t"}`.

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
| `.factory/note-<mid>.md` | Client, private (by hand, optional) | A note for the brief of one milestone, such as `note-m4.md`: behaviour only, never hidden checks, roles or models. Copied into every new brief of that milestone at its end, as "Note from the Client" (only "Who does what" may follow). It takes effect at the next `prepare`, `answer` or `reject`, not at once. It is refused while git tracks a file under `.factory/`. Never write one for a product that still runs 1.2.0: there it counts as tampering |
| `.handoff/app.json` | Engineering | Build, start/CLI, localhost URL, ready path, and full `suite` command. A product with a server and a command is `"kind": "http"` with `cli` too, and the hidden checks reach both |
| `.handoff/delivery.md` | Engineering | Summary, requirement-to-test mapping, commands run, optional UX/security notes |
| `.handoff/ux-evidence/` | Engineering (UI only) | Captured screenshots, console/network logs, and a11y snapshot |
| `.handoff/ux-review.md` | Engineering (UI only) | Engineering technical UI/a11y self-review (`READY` / `FIX-FIRST`) |
| `.handoff/verdict.md` | Client (`accept`/`reject`) | `ACCEPTED` or `REJECTED` with observable `SCENARIO:` lines and ratchet findings |
| `.handoff/last-verify.json` | Script (`verify`) | Filtered verification report (no hidden scenario source or paths); `ratchets` holds `ok`, `violations`, `metrics` and `warnings` |
| `.handoff/quality.csv` | Script (`accept`) | Per-milestone numeric quality trend ("Code Rules") |
| `.handoff/claude-review.md` | Script (`claude_reviews` on) | The findings of the last review by `Claude Code` ("Reviews by Claude Code"); copies in `<repo>.logs/reviews/` |
| `.handoff/contractor.md` | Script (`dispatcher`) | Exists only while a contractor is offered: its existence **is** the offer. What it may get, the order format, the rules, batches left in this round |
| `.handoff/work-orders/<nn>-<slug>.json` | Engineering (optional) | One work order each, at most 8 files of 64 KB |
| `.handoff/work-orders/results.md` | Script | Per order: id, title, status, who, commit and note. Anything the contractor wrote, printed or named is under a "not checked" heading; a long review is in a file of its own, named on an `- answer:` line |
| `.handoff/work-orders/done/r<round>-b<batch>/` | Script | The orders of a finished batch, and `<id>.md` for each long review ("What the Contractor Says") |
| `.handoff/work-orders-<mid>/` | Script | The whole folder, renamed when that milestone is accepted |
| `.handoff/design-review.md` | Script (a `design` order that ends `done`); Engineering may add to it or write its own | The whole answer to a design check |
| `.handoff/check-report.md` | Engineering (the `check` job, "AGY's Jobs") | For the Client, at most 40 lines: what was checked and in which commits, what was changed, what is still open, who reviewed what. The script removes an old one before each check |
| `<repo>.logs/agy-checks/<mid>-r<round>-b<batch>.md` | Script | Outside the repo, closed to `agy`: a copy of that report, at most its first 20,000 characters |
| `<repo>.logs/autonomy.jsonl` | Script (`factory_tool.py`), append-only | Outside the repo and the record: questions asked and steps taken without asking ("Autonomy") |
| `<repo>.logs/readings.jsonl` | Script (`dispatcher`), append-only | What AGY and Claude Code had used at the start of each step ("Hand-Over") |
| `<repo>.logs/start-command`, `hand-over.md` | Script (`track.py hand-over`) | How the run is started, and the last page |
| `<repo>.scenarios/<mid>/` | Client (QA) | Outside the repo: `scenarios.json` + stdlib black-box scripts |
| `<repo>.logs/checks/` | Script (check reader, only with its consent) | Outside the repo: the reading's folder, a copy of the checks, progress, doubts and answer ("Check Reading") |

## Code Rules

`code_rules.py` judges code with one table of limits, printed by `code_rules.py limits` and the same in every kit. Only new or worsened code breaks a rule. `verify` fails on a blocking finding and shows warnings, which fail nothing. A work order gets the same check before its commit, and the contractor is told the product's limits, how complexity is counted, how many equal lines are a copy, and that a secret is refused. With `claude_reviews` on, a script also applies the rules to a delivery before anyone reviews it ("Reviews by Claude Code").

**Old code** is that of the milestone's `quality_base`: the commit of its first handoff. It never moves, while `baseline.head` does with each answered question. A record without it is read with `baseline.head`. A work order is judged against `HEAD`, by the rules of `quality_base`. A file that was unreadable at the start gets no function limits in that milestone: a new function of any length passes there.

**Fields**, in `.factory/record.json` and copied to `.handoff/milestone.json`; the copy counts for nothing. Absent in older files:

```json
{"code_rules_sha": "<64 hex, the checker's files>",
 "milestones": [{"id": "m6", "quality_base": "<commit>",
   "quality_exceptions": [{"key": "complexity:app/x.py:parse", "value": 12, "reason": "…", "round": 1, "t": 0.0}]}]}
```

**Commands**, both refused while a dispatcher holds the repo:

- `factory_tool.py allow <repo> "<key>" --reason TEXT` excuses a finding that blocks now, while its value is not higher: `allowed <key> at <value> for <mid>`. A changed `.quality.json` can never be allowed. A dispatcher rejects a failed delivery by itself, so an exception needs a pause. An exception for a `secret` also covers another secret of the same kind in that file, up to the same count.
- `factory_tool.py allow <repo> --present --reason TEXT` excuses every finding that blocks now, each in the same way: `allowed <count> findings for <mid>`. It is for code written before a newer kit added a rule, so that the milestone can go on: later code gets the new rules, and an excused finding that gets worse blocks again. It is refused when nothing blocks, when `.quality.json` was changed, when a `secret` blocks (each needs its own `allow` with its key), and together with a key.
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
| `orders-done` | Script, when no order is waiting or running; or a final review with must-fix findings, or broken code rules found before it | `orders-ready`, `delivered` | `delivered`, `needs-clarification`, `orders-ready` |

`factory_tool.py deliver` also sets `delivered`, from `orders-done`, `rejected` or `needs-user` ("Autonomy").

Engineering writes orders only when `.handoff/contractor.md` exists. The states still run when the contractor is off: the script then returns every order, and another `agy` call follows.

`orders-ready` counts only with at least one `*.json` order and a batch left (3 per round); otherwise the milestone becomes `delivered`. A batch is closed as soon as the milestone leaves `orders-ready`, however it left (also by hand). It counts as used.

**Work batches.** `work_batches` of the milestone in `.factory/record.json` (`{"1": 2}`: round, batches) counts the batches with at least one order that is not `design`. A batch of `design` orders only does not count, though it uses up one of the 3, so after one in the same round the third work batch cannot happen. The third gives one notice, `third-batch`: `<mid> round <n>: a third batch of work orders was handed over; the reason should be in .handoff/check-report.md`. Nothing is held back. `track.py report` shows the counts.

### AGY's Jobs

Each `agy` call is one job of a table in `agy_jobs.py`; the first row that fits wins.

| Job (`job` in `runs.jsonl`) | Milestone state | Conversation |
|---|---|---|
| `research` | `research` | the milestone's |
| `review-fixes` | `orders-done`, or `ready-for-engineering` after a question, while AGY owes an answer to a final review | a new one |
| `design` | `ready-for-engineering`, `ready-for-shop`, otherwise | the milestone's |
| `design-answer` | `orders-done`, when every order of the batch was a `design` check | the milestone's; a new one with `fresh_after_design` on |
| `check` | `orders-done`, otherwise | a new one |
| `remediate` | `rejected` | the milestone's |

"The milestone's" is the conversation in the record; with none there, `agy` starts one. A `check` never passes `--conversation`: it checks and joins what came back from files alone, so the long conversation of the design is not paid for again. Its conversation becomes the milestone's, so later calls go on in it, not in the old one. A check that fails leaves the record without one.

After a batch that `Claude Code` reviewed, the check is told to act on its findings and to launch no batch auditor for those commits; a security audit that is due stays AGY's. `review-fixes` reads the findings, fixes each real must-fix with a test, designs nothing new, commits, updates `delivery.md` and marks delivered; it gets no contractor offer. If AGY asks a clarification during it, the job after the answer is `review-fixes` again.

A check is asked to write `.handoff/check-report.md` before it ends, in whatever state. The script copies it to `<repo>.logs/agy-checks/` and notifies `agy-check`: `<mid>: the check is in .handoff/check-report.md`, or `<mid>: the check left no report`, which is no failure. No word of the report goes into the notice. The step kind and key stay `engineer` and `<mid>:engineer:<round>` for every job but `research`.

## Check Reading

With the check reader on for a product (`staffing.py check-reader on <repo>`; off by default, separate from the contractor), Vibe reads the hidden checks inside the `scenarios` state, after they load and before the handoff. `docs/spec.md` and the checks then go to Mistral. No state or milestone record field is added.

1. **Reading:** one Vibe session (`mistral-5-flash`, `high`, `read_file` only) gets copies of the spec and the checks in a sealed lock ("Contractor Lock"). An answer whose last line is `NO DOUBTS` ends the step.
2. **Correction:** otherwise one `claude -p` session (`sonnet`, `medium`) gets the answer as unverified claims, marked as in "What the Contractor Says", and corrects each check the spec proves wrong or dismisses the doubt. It is kept only when the session succeeds, `scenarios.json` loads and the set of scenario ids is unchanged; otherwise every check file is restored byte for byte.

It never holds the run. Vibe missing, signed out, held back, refused or timed out, its lock unproven, or a failed correction: the checks as written are handed over. A signal ends the running session; a pause ends the reading and lets a correction finish. After a crash or stop, the next run does not write the checks again (unless the spec changed or the saved files no longer match); it repeats only the cut session, and no session starts a third time. Only checks that cannot be restored stop the step.

| File in `<repo>.logs/checks/` | What it holds |
|---|---|
| `reading/` | The Vibe session's folder; wiped at the start and end of the step and before every work order |
| `<mid>/before/` | Byte copies of the checks that loaded; removed at the end of the step |
| `<mid>/progress.json` | Spec and check hashes, phase (`read`, `fix`, `done`), starts, what is still to be told. A pause or signal that cuts the trial's step also writes it, adding `tested` (whether the trial had finished), also with the reader off; with the reader off it is removed at the handover |
| `<mid>/doubts.md` | Vibe's answer, when it had doubts (kept for you) |
| `<mid>/answer.md` | Claude Code's answer (kept for you) |

`runs.jsonl` gets a line `<mid>:check-reading:<round>` (role `check-reader`, backend `vibe`) and, after doubts, `<mid>:check-fix:<round>` (role `client-qa`, backend `claude`). Notices have kind `check-reader`, in fixed words only: nothing Vibe or a check says.

## Testing the Hidden Checks

Only with the product's `autonomy` switch on. Both steps use one kind of session of Claude Code (`checks` in `staffing.json`: `opus`, `medium`; run role `check-tester`). It reads and writes with permission rules only, never reads the product, and may write only in the folders of the checks it is given. What it leaves is kept only when the session succeeds, every `scenarios.json` loads with the same scenario ids, every scenario that ran a script still names one and every script parses; otherwise every folder is put back byte for byte. No session starts when the folders cannot be copied first (a check left a link there, say; the trial removes such links before its session). A session that was killed is put back by the next run. No script can prove that a corrected check still asks enough.

**Trial** (state `scenarios`, after any check reading, before the spec is committed and handed over):

1. A script notes what costs nothing: scripts Python cannot parse and, once a milestone is accepted, how the new checks do against the product as it is (a check that passes before the work, one that ended without saying what it saw, or a product that did not start). That run is kept as round 0.

   The product runs on a throwaway copy in the temp folder, deleted afterwards: ignored files and `.git` included; not `.factory/`, sockets, pipes or a `.git` that is not a folder. Under the Factory's lock, the real folder and its git folders (also one kept elsewhere) are closed to writing, and the copy's `.factory/` to reading and writing. As in the real folder, the product cannot write git's settings there (`config`, `commondir`, `gitdir`, `hooks/`, `modules/`, a nested `.git`) or move `.git`: git runs programs named in them, and the checks run unlocked. Nor can it write beside the copy, or make a `.git` or `HEAD` in any folder above it. Without a lock (`--no-agy-sandbox`, or not macOS and no wrapper), only the copy protects: code that holds the real folder's absolute path can still write there. With `--worker-wrapper`, no product is run on the copy, and the session is told that no check was run. A killed run can leave the copy behind.
2. One session gets these notes as claims, with the charter, the spec and the checks, and corrects a check only to match the spec.
3. What the spec leaves open goes to `<repo>.logs/spec-gaps/<mid>.md` (at most 20 lines).

A failed or refused session never holds the run. A script that still cannot be parsed is never handed over: a failed step, and the next run writes the checks again.

**Twice** (state `delivered`, after a failed verify). A check has failed twice when the last failed verify of the milestone and its latest earlier one of another commit both name it, with no passed verify in between; checks of earlier milestones count. The source is `.factory/verify.jsonl`, whose lines now carry `head`; a line without it counts as another commit. A `verify` by hand writes no line. Before the session, Claude Code's reserves are asked and **hold** the run. The session reads the spec, each failing check with its log and, for a check of an earlier milestone, the spec at that milestone's acceptance; the present spec wins where it changes an earlier one on purpose. It names each check `product`, `spec` or `check`.

- A corrected check is verified again at once: the milestone stays `delivered`, no round and no `agy` call.
- Otherwise the milestone is rejected as before. `.handoff/verdict.md` gets `## Checked twice`: for `product`, that the product is wrong; for `spec`, to ask in `.handoff/questions.md` first. These lines stay in later verdicts while the check fails.
- Each check is looked at once in a milestone, also when the session failed. One that was stopped is not counted.

| File in `<repo>.logs/` | What it holds |
|---|---|
| `checks/<mid>/check-trial-was/`, `check-twice-was/` | The checks as they were, when something was changed. A later session of the same kind only adds the folders not there yet |
| `checks/<mid>/check-trial-answer.md`, `check-twice-answer.md` | The session's answer |
| `checks/<mid>/check-trial-before/`, `check-twice-before/` | The copies while a session runs |
| `checks/<mid>/twice.json` | Which checks were looked at, in which round, and the fault named |
| `checks/<mid>/specs/` | Specs of earlier milestones, for the session |
| `spec-gaps/<mid>.md` | Gaps in the spec the trial found, in the spec's words |

Writing the checks again clears `checks/<mid>/`. They are not written again while they still stand: after a reading, or after a pause or signal cut the trial's step (a finished trial is then not repeated). Notices have kind `check-trial` and `check-twice`: fixed words, counts, ids and paths, never a word of a check or of the session.

## Fix Milestones

`factory_tool.py add-fix <repo> --outcome TEXT --faults FILE [--critical no] [--on-word TEXT]` adds a milestone that only repairs faults of the latest accepted one, and prints `added <mid> (fixes <mid>): <outcome>; start the run again to go on`. Its id is the highest number plus 1, its place directly before the first milestone that is not accepted (else last), and it carries `"kind": "fix"` and `"fixes"`. The charter is not changed. The faults are copied to `<repo>.logs/fixes/<mid>.md`, which Engineering cannot open; the spec writer reads them, writes at least one requirement for each and adds nothing else. From there it is a milestone like any other.

Refused with exit 2 and nothing written: a dispatcher holds the repo; the switch is off and there is no `--on-word`; a dirty tree; no accepted milestone; the current milestone has started; an outcome that is not one line of 1 to 200 characters; a faults file that is unreadable, empty, too large, not UTF-8 or names the hidden checks; and without `--on-word`, no `--critical no`, or `unattended.fixes_in_a_row` (1) repairs already waiting or last accepted.

## Less Work for AGY

Four product switches, off by default ("Staffing" in the dispatch skill). With all off, files, prompts and calls are as in the version before, except that an order may carry the `critical` key. Before each AGY engineering step the script keeps this as the last section of `.handoff/brief.md`, one line per switch that is on (the second and third only with the contractor on; none, no section):

```markdown
## Who does what in this milestone
```

It names who reviews, who builds failed orders, who writes screen tests and whether the design check is followed by a new conversation.

## Reviews by Claude Code

With `claude_reviews` on, with or without a contractor:

- **Batch:** before a batch closes, its commits (Vibe's and the builder's). No commit, no review.
- **Code rules first:** before a final review, a script applies the rules to the delivery. Broken: a `rules` record and a page headed `# Review by Claude Code: <mid> round <n>, final (code rules, by script)`, state `orders-done`, no session and no round used. Once per round and verdict; broken a second time, no review is made and the checks judge. The page is `<repo>.logs/reviews/<mid>-rules-<base8>-<head8>.md`, and its findings are owed like must-fix findings.
- **Final:** before a delivery is judged, at most one per verdict. A batch review of the same two commits stands for it only when it covers the whole milestone (from `quality_base`), never only the new commits. The first of a round is of `quality_base..HEAD`. After a verdict that left the round as it was (the last round, rejected, then `answer` or an extra check), it is only of the commits since the last final review (`covers: only the commits since ...` on the page); nothing new, no review; that commit no longer behind `HEAD`, the whole again. After a reopen it is the whole. A tree with uncommitted files is not reviewed before the checks, which reject it; when the test suite removes those files and they pass, it is reviewed then, before it is accepted. With must-fix findings the milestone goes back to `orders-done` for `review-fixes`; `round` does not change. AGY's answer goes to the normal checks and is not reviewed again. Smaller findings are only listed.
- **The session** (`less_agy.review_model`, `review_effort`: `sonnet`, `high`) gets a fresh copy of `HEAD` without `.handoff/` and the diff (at most 400,000 characters; whole files are left out and named). It never sees hidden checks, verdicts, check reports or the contractor's words, and can write nothing. It is sealed like the backup ("Contractor Lock").
- **At the reserve** of `Claude Code` the run holds. A session that fails or answers in the wrong form is a failed step: tried again, `needs-user` after 3. A review is never skipped and never given to AGY.
- **Never repeated:** the answer is saved under its two commits before the record is written, so a finished review survives a stop. A session cut before its answer starts again. A pause lets it finish.

The record is `claude_reviews` of the milestone in `.factory/record.json`, newest last, with no finding text:

```json
{"kind": "final", "round": 1, "verdicts": 0, "orders": [1, 1], "base": "<sha>", "head": "<sha>",
 "must_fix": 2, "smaller": 1, "fix": "asked", "t": 0.0}
```

`kind` is `batch`, `final` or `rules` (same keys); `fix` is `""`, `asked` or `done`. `verdicts` tells a round from the same number after a reopen, which sets it to -1 on earlier records. `claude-review.md` lists the commits, "Must fix" and "Smaller", each as file, line, problem and "Right when". The reviewer is asked for at most 20; all it reports are listed. Findings are claims to check. `<repo>.logs/reviews/<mid>-<kind>-<base>-<head>.md` keeps each page. Notices have kind `claude-review`; `runs.jsonl` has `<mid>:review:<round>`, role `reviewer`.

## Autonomy

A product switch of its own, off by default (`staffing.py autonomy on|off <repo>`; `less-agy` does not touch it). It is read by the dispatcher (testing the hidden checks, the guard on locked files), by `factory_tool.py deliver`, `add-fix`, `prepare`, `answer` and `standing-go`, and by the hand-over page. What the supervising session may then do unasked: `references/playbook.md` of the dispatch skill.

**`factory_tool.py deliver <repo> [--saved-data no | --saved-data-checked TEXT] [--on-word TEXT]`** exits 0 with `<mid> round <n>: delivered (<action>); start the run again to have it checked`, or 2 with one reason per line and nothing written. It is refused while a dispatcher holds the repo, and without the switch or `--on-word`. Every case needs a clean tree, an empty tamper check, a valid `app.json` and the code rules.

| Action | State | Also needs |
|---|---|---|
| `finish-delivery` | `orders-done`, nothing owed to a review | This round's batch closed; a `contractor` line of this round in `runs.jsonl`; `delivery.md` naming the milestone, and it and `check-report.md` newer than that line's end; a commit since the batch opened without a `Factory-Order:` or `Factory-Repair:` trailer |
| `own-fix` | `orders-done` owing a review fix, or `rejected` | A commit after the judged one. Without `--on-word`: a saved-data flag, and every `Critical:` line of `docs/architecture.md` and `.handoff/delivery.md` is `no`, with at least one present |
| `extra-check` | `needs-user` after a rejection of this round | As `own-fix`; and without `--on-word`: fewer than 1 earlier extra check in the milestone, no question waiting for the user (`.handoff/answers.md` starting `NEEDS-USER:`), and a last verify of this round that failed on the code rules only |

It marks the findings owed `done`, sets `delivered` without a new round, and records an extra check as `m["extra_checks"] = [{"round": 3, "head": "<sha>", "t": 0.0}]` (absent means none). A failed extra check ends at `needs-user` again.

**Locked tests.** With the switch on and a recorded baseline, nothing takes a new baseline over a tamper line other than the changed `docs/spec.md`, or the changed test would become the rule. Once a milestone was handed over, `prepare` counts the changed spec too: it is a gap being closed. `factory_tool.py answer` and `prepare` refuse without `--on-word` or a standing go with `--critical no` ("Standing Go"). The dispatcher, before it writes the hidden checks or answers a clarification, stops instead: run status `needs-user`, the milestone still `scenarios` or `needs-clarification`, no session and no failure counted. In each case ask the user, then run `factory_tool.py answer <repo> --text TEXT --on-word TEXT` (or `prepare` with `--on-word`, if that is what refused); in `scenarios`, `answer` only takes the new baseline.

**The log**, `<repo>.logs/autonomy.jsonl`, one JSON object per line:

```json
{"t": 0.0, "milestone": "m7", "round": 1, "kind": "asked", "question": "…", "recommended": "…", "picked": "…", "followed": true}
{"t": 0.0, "milestone": "m7", "round": 3, "kind": "did", "action": "extra-check", "head": "<sha>", "on_word": "", "saved_data": "no"}
```

`action` is `finish-delivery`, `own-fix`, `extra-check`, `locked-tests` or `spec-gap` (with `changed`; `spec-gap` when the spec is among them), `add-fix` (with `fixes` and `faults`) or `screen-pass` (with `smaller`, the kept file). A step taken under a standing go has `"go": <its time>` and an empty `on_word`; a go given or ended is a line of its own:

```json
{"t": 0.0, "milestone": "m7", "round": 1, "kind": "go", "word": "…", "covers": ["spec-gaps"], "until": 0.0}
```

`factory_tool.py asked` adds the questions and never writes the record; `--count` prints one line per milestone. `on_word` and `saved_data` are what was said, logged and not proven.

## Standing Go

One word of the user that holds for a set time, for an unattended run.

```
factory_tool.py standing-go <repo> --word TEXT --covers spec-gaps[,locked-tests] [--hours N]
factory_tool.py standing-go <repo> (--show | --end)
```

It is kept in `<repo>.logs/standing-go.json` (`version`, `t`, `until`, `covers`, `word`), outside the repo and the record, so it can be given while a run is on. One at a time: a new one replaces it. It ends at `until` (`unattended.go_hours`, 24, at most `go_max_hours`, 72) or by `--end`, and counts only with `autonomy` on.

It lets `prepare` and `answer` through only with `--critical no` on the command, and only when it covers every change: `spec-gaps` the changed spec, `locked-tests` changed tests. Never the charter, a deleted file or a protected config, a push, a higher limit, a critical matter, and nothing of `deliver`. The run itself never uses it. `--critical no` and the word are logged, not proven.

## Hand-Over

`track.py hand-over <repo> [--start COMMAND]` builds a page from the record, `runs.jsonl`, `state.json`, `staffing.json` and the two logs, prints it and writes `<repo>.logs/hand-over.md`. It never copies `state.json`'s message, `notify.log`, a finding, a question, a run's `why` or a tool's output. `--start` is kept in `<repo>.logs/start-command`, its `--max-steps` removed. A `--milestone` value in it is shown as the current milestone's id. The page says which standing go counts (its names and end, never the word) and marks a step taken on it.

`<repo>.logs/readings.jsonl` gets one line when a step starts, also with every switch off (it is then the only new file of a run), shares used: `{"t": 0.0, "key": "m7:order:1", "agy": {"gemini-weekly": 0.35}, "claude": {"seven_day": 0.16}}`. The page's Claude Code figure is the sum of the rises between them (a fall counts as a reset): at least that much, other sessions included.

**Limits.** `Claude Code`'s own fix is checked by the scripts and hidden checks but not reviewed again by anyone else; only its effect on saved data is checked, by a fresh helper, as the playbook asks.

## Stop Between Steps

`dispatcher.py stop-after-step` writes `.factory/stop-after-step`. The step that runs finishes, a work order included; a hold ends. The run exits 0 with status and notice `stopped`, and no failure is counted. A pause wins. A request left by a run that ended by itself (`waiting`, `needs-user`, `--max-steps`) is dropped by the next start; after a failed step or a crash it stays. `less_agy.milestone_limit` ends a run the same way before an AGY step (notice `agy-limit`), once the milestone's `quota_start` and `quota_end` readings add up to it. It is a lower bound: a step that has started may pass it, a run without readings counts nothing, and interactive mode has no limit.

## Work Orders

Engineering writes the orders, commits everything, sets `orders-ready` and ends its turn. Exactly these keys:

```json
{"version": 1, "kind": "build", "title": "Parse the usage file",
 "goal": "What to do: interfaces, names, edge cases. Up to 8000 characters.",
 "allow": ["bridge/usage.py", "tests/usage/**"], "read": ["docs/spec.md"],
 "proof": "python3 -m unittest tests.usage.test_parse"}
```

- File name `^[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*\.json$`, `nn` unique. A file with any other name is refused and shown as `order file <n>`, never by its name.
- `kind`: `build`, `test`, `test-first`, `fix`, `review` or `design`. `title`: one line, at most 120 characters.
- `allow`: 1 to 20 entries, each an exact relative file or a folder ending in `/**`. No other wildcard, no `..`, `~`, leading `/`, backslash or bare `**`.
- `read`: 0 to 20 files tracked by git. `proof`: one command, no `&&`, `||`, `;` or `|`, nothing that deploys or installs without asking.
- `critical` (optional, `true` or `false`): only exactly `false` lets `Claude Code` build the order while `claude_orders` is on, after a failure or as the backup. `contractor.md` asks for it while `claude_orders` is on: sign-in, personal data, money, data that cannot be restored and a root cause nobody found are critical. A split part keeps `false`.
- `review`: `allow` is `[]`, `proof` is `""`, `read` has at least one file.
- `test-first`: new tests, ordered before the code they test ("Tests First").
- `design`: the same rules as `review`, for a written design before code exists. At most one per batch, by order number: a second one is refused.
- The contractor cannot run commands or set the executable bit: for a program, commit an executable stub (mode 100755) first and order only its content.

An order ends `done` (committed, or reviewed), `returned` (Engineering does it) or `refused`. An order gets 2 attempts, or 1 when the contractor's answer has a line that starts with `CANNOT DO:`: it says that the order is impossible as written, so its changes are dropped, no proof is run, and the order is returned at once with the reason. This does not hold for a `review` or a `design` order.

**The next try gets the files back.** A try that broke no rule, and failed only because its proof did not end as it must (`the proof failed`, or `the new tests do not fail as tests of missing code must`), leaves the files it wrote under `allow`. The next try of the same order finds them in its copy, the prompt names them, and Vibe repairs them instead of writing everything again. This also holds for the third try that Claude Code asks for (`retry` or `test`).

- All files come back, or none. None come back when the next try is another worker's (Vibe or Claude Code), when the order file is another, when `allow` does not cover a path, when a path differs only in upper or lower case from a committed one, when `HEAD` has changed one of the files since, or when the record of them is damaged or cannot be written back. The try then starts from the committed files.
- Vibe cannot delete a file, so one it no longer needs can only be changed.
- Any other end of a try deletes them: `done`, a broken rule, a limit, `CANNOT DO:`, a proof that could not run, a changed repository, a crash. The next try starts clean.
- A try given back (pause, signal, Vibe not available) did not count and leaves them.
- They wait in `<repo>.logs/contractor/kept-<mid>-r<round>-b<batch>-<id>`, outside the record. Vibe can neither read nor write that file, and a proof cannot write it. An order `returned` after its last failed proof keeps it until Claude Code has decided. A batch that opens or closes deletes every one.

**A second session in the same try.** When the only fault of a try is the code rules, the same worker gets one more session in the same copy, told what the script found, within what the first left of the try's time and tokens. It needs: no limit broken by the first; an order that writes files; no `CANNOT DO:` or test-correction request; no other broken rule (a first session may have left settings in the copy); at least 120 s left, and for Vibe 200,000 tokens. It does not count as another attempt. Then the copy is judged and proven as after one session. `runs.jsonl` has one line, with `rules_found` and both sessions' tokens. A second session that is stopped, refused or paused gives the try back, as a first one does: one refused by the allowance loses the first session's files.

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

## Tests First

A `test-first` order has the same keys. It is refused when read unless `proof` runs `python3 -m unittest` or vitest, the only runners whose output the script reads. It adds new test files only, has the time limit of a `test` order, and gets the same code rules.

Its proof has to fail: at least one test runs, none passes or is skipped, and every error is a failed expectation (`AssertionError`, `TestingLibraryElementError`), `NotImplementedError` or says `not implemented`. A file, module or `setUpClass` / `beforeAll` that fails before its tests run refuses the attempt. So Engineering commits stubs that raise `NotImplementedError` or throw `Error("Not implemented")` first. Otherwise the note is `the new tests do not fail as tests of missing code must`, and the next attempt is told what was wrong. A test for a bug where today's code raises another error (a `KeyError`, a `TypeError`) has to catch it and fail there: `self.fail(...)` in Python, `expect.fail(...)` in vitest. A script cannot see a wrong expected value, or a fault behind the first call of a stub: those surface when the code is built ("A Faulty Test").

A `build` or `fix` whose `proof` names a file in `allow` of a `test-first` order of the same batch that is not `done` (a test that git already has does not count) is returned without a session: `the tests it must pass were not written`. Number the tests before the code.

For a `build` or `fix` with such a runner the script also runs the proof:

- **Before the first attempt**, at most 120 s: the prompt gets up to 12 failing tests with their errors. An error of the script skips it.
- **After the commit**, on purpose broken: at most 8 places in the new and changed lines (a comparison or `and` / `or` turned round, a `not` removed), within 120 s. A break after which the proof still passes was not noticed. This only reports: the order stays `done`, and a break of equal meaning can be reported too.

## A Faulty Test

When no correct code could pass a test, Vibe may correct it in the session that finds the fault, with a `build` or `fix` whose proof has such a runner. It ends its answer with a line that starts with `TEST WRONG:`. Not offered to the Claude Code backup.

- **Which tests:** existing test files that the proof names, never one recorded in the milestone's baseline or present at its `quality_base`. So the tests of the milestone's start never change; after a question answered in mid-milestone, neither do those written before it.
- **Script checks,** each a refusal: at most 60 changed lines; every test name kept; not fewer assertions; not more skips; no code rule broken; the corrected proof, without Vibe's code, still fails; no test of it fails there because a module or package cannot be found.
- **Approval:** one Claude Code session (`sonnet`, `medium`) that can change nothing. It sees the product with the new test whole and without Vibe's code, the old test as a diff, the order, what the proof printed and Vibe's reason, never the hidden checks. Only a last line that is exactly `APPROVED` approves. With Claude Code under its reserve, nothing is approved and the batch goes on.
- **Then:** an approved test is committed with the trailers `Factory-Repair: <marker>` and `Factory-Contractor: Vibe (<model>)`, and the code has one more attempt if it still fails. A refused one stays as it was.

One approval per order, at most 3 per batch. It is a line in `runs.jsonl`: `<mid>:test-approval:<round>` (role `test-approver`, backend `claude`), `why` `corrected` or `refused`. Engineering sees every correction in its results and in the history.

## Record, Results and Pauses

Items of `m["orders"]["items"]` in `.factory/record.json` have three more keys, absent until set, so older records load unchanged: `"before": "failed"` (or `passed`), `"repair": "corrected"` (or `asked`, `refused`), `"breaks": [8, 5]` (tried, not noticed). `results.md` has these lines after `- note:`, only when they hold:

```
- proof before the work: passed
- test corrected: <commit> (Vibe wrote it, Claude Code approved it); check that it still demands as much
- test correction not approved by Claude Code
- broken on purpose: 5 of 8 not noticed; order more cases
```

`; order more cases` only over half. The places (`bridge/x.py:41: == became !=`) are under the contractor's words. The commit of a correction is found by its trailer, never read from the record.

| Moment | Pause or signal | Crash, then restart |
|---|---|---|
| The run before the work | attempt given back | attempt counted, `cut short` |
| Script checks and approval of a correction | attempt given back, `repair` removed | from the approval session on, `asked` stays: this order asks nobody again; after a crash during the script checks it may ask later |
| Commit of a corrected test | finishes | half-written files are undone; a finished commit counts |
| Vibe's code after it | attempt given back; the corrected test stays | as for any attempt |
| Files kept from the try before | they stay for the next try | the crashed try deletes them; the next one starts clean |
| Breaks | no further break; the order is `done` | `done` by its commit, without the line |

## What Is Accepted Back

The contractor's folder is compared file by file with what it was given; whole files are taken, never a patch. One broken rule refuses the whole attempt. Files that came back from the try before ("Work Orders") count as this try's work: every rule below and the proof run on them as in a first try.

1. No link, pipe, deletion, control character or non-UTF-8 name; no NUL byte in a file; at most 40 files, 256 KB each, 1 MB together.
2. The path matches `allow`, is not ignored by git, and does not differ only in upper or lower case, or in another spelling such as `ſ` for `s`, from a tracked file. A file that git does not track and that is already on disk is never written over, under any spelling the disk takes for it. The names in rules 3 to 5 are compared the same way.
3. Never: protected agent or factory settings; a path with a segment `.vibe`, `.handoff`, `.github` or one starting with `.git`; `docs/charter.md`, `docs/spec.md`, `docs/map.md`; any file recorded in the milestone's baseline.
4. Never, in any folder and any case: `package.json`, `package-lock.json`, `pyproject.toml`, `setup.cfg`, `setup.py`, `tox.ini`, `pytest.ini`, `conftest.py`, `makefile`, `tsconfig.json`, `vite.config.*`, `vitest.config.*`, `jest.config.*`, `sitecustomize.py`.
5. `build` and `fix`: no existing test file ("A Faulty Test" is the one exception) and no file named in `proof`. `test`: only test files. `test-first`: only new test files. `review` and `design`: no change at all.
6. `build`, `test`, `test-first` and `fix` change at least one file. A `review` or `design` order returns text.
7. `build`, `test`, `test-first` and `fix` add no blocking finding of the code rules to `HEAD` ("Code Rules"). The attempt's detail names at most 20.

A `build`, `test` or `fix` must then pass its `proof`; the proof of a `test-first` order must fail as "Tests First" says. The script commits the files itself, with the trailers `Factory-Order: <mid>/r<round>/b<batch>/<id>` and `Factory-Contractor: Vibe (<model>)` or `Factory-Contractor: Claude Code (sonnet)`.

In the copy, the lock also refuses a write to `hooks.toml`, as to Vibe's other setting files: a hook there would run commands in a later session.

Nobody reviews their own work. A review or design check goes to neither worker when an order commit of this milestone by Vibe touched a file it reads, also one made before a clarification or before the file was renamed (when git cannot say who wrote it, Vibe counts as the author); such a commit by Claude Code keeps the review from Claude Code. These rules, the proof and the commit are the same for both workers. A Claude Code session that fails returns the order at once.

## What the Contractor Says

The contractor here is Vibe or Claude Code, its backup. Proof output, the failing tests of the run before the work, the places of unnoticed breaks, refused paths, commit errors, the error of a failed Claude Code session, review text, the reason of an impossible order and the last 2,000 characters of the answer to a failed `build`, `test`, `test-first` or `fix` are under the heading `Contractor's words (not checked; may be wrong)`, 6,000 characters at most. This holds for failed and returned orders too. A note holds no text from the contractor: fixed words and counts, such as `the proof failed` or `2 rule(s) of the work order were broken`.

Two answers of a `done` order go whole to a file of their own instead, 60,000 characters at most: a design check's ("Work Orders"), and a review's when it is over 6,000 characters. That review is in `.handoff/work-orders/done/r<round>-b<batch>/<id>.md`, under the title `# Review by the contractor` and otherwise laid out like `design-review.md`. `results.md` then has the line `- answer: <that path>` after the note, and no words for that order. A restarted round uses the same folders again, so such a file counts as the contractor's answer only when `results.md` has its line.

The contractor's strings can still be in committed file names and contents, in `applying` in `.factory/record.json` while files are written, in Vibe's error message in `~/.factory-kit/vibe-ledger.jsonl`, in the `kept-*` files of an open batch, and in the `words-*` files and `prompt.md` in `<repo>.logs/contractor/`, which stay after the run (outside the repo, closed to `agy`).

An interrupted write is undone at the next step. If someone else changed one of those files, or git fails, nothing is undone and the run stops at `needs-user`. The message does not name the files: they are under `applying` in `.factory/record.json`.

Two cases are not covered. A tracked file you save in the few milliseconds between the last check and the write is overwritten. After a crash, a new file you create at the very path, with the very bytes the contractor was about to write, and not ignored by git, is removed as the script's own.

## Returned Orders

Who decides what happens to a piece: a script first, then at most a short Claude Code session, else AGY Gemini.

**Before anyone starts.** A sensitive order is `returned`: AGY's label `sensitive` in `.handoff/labels.json`, or in `title`, `allow` or `proof` a word for sign-in, personal data or money (`order_rules.py`; camelCase names are split, so `LoginForm` counts; a word in the `goal` is only shown). An order is too large when `allow` has more than 2 entries in a `build`, or 1 in a `test` or `test-first` (a `folder/**` is one entry; `fix` has no limit). While Vibe is available, Claude Code is then asked to `split` it or `retry` (run it as it is). `retry`, or any doubt, runs it as it is: too large never gives work to AGY Gemini.

**Before a batch closes,** each `returned` order that nobody has decided about, once. AGY Gemini gets it without a question when it is a `review` or `design`, was split from another, has a changed file, is sensitive, was not last tried by Vibe (Claude Code does not judge its own work), or Vibe is not available. Else Claude Code answers:

- `retry`: one more try, with its advice.
- `test`: the same, and Vibe may correct the test; offered only where "A Faulty Test" allows it, and a second session, not told of the first, approves the correction.
- `split`: 2 to 4 orders that may change only the files of the original, cover all of them and share none. Offered with 2 or more `allow` entries or a `folder/**`. The original is filed under `done/` with status `split`; the parts run in the same batch.
- `agy`: AGY Gemini does it. Also the outcome of a failed session or an unclear answer.
- `claude` (only with `claude_orders` on): the order is right but needs a stronger worker.

**Handed to Claude Code** (`claude_orders` on). Wherever a failed order would go to AGY Gemini, also after a failed or unreadable decision, or a last Vibe try after `retry` or `test` that failed, it goes to `Claude Code` instead, unless one of these holds: no order file, `review` or `design`, sensitive, not `"critical": false`, no counted try, or `Claude Code` already worked on it. The `agy` answer stays AGY's. The order waits again with 2 tries (`builder` and `decision` are `claude`), starts from `HEAD`, and is built like the backup's: same copy, rules, proof, commit and "Contractor Lock" (permission rules, no system sandbox, no shell or network tool). At the reserve the run holds. A failed session ends it after 1 try; then AGY does it. A session cut by a crash while deciding still goes to AGY.

An order returned because its tests were not written waits again when a `test-first` order of the batch does.

**The session** is `sonnet` at `medium` effort, in a fresh copy of `HEAD`, can write nothing, and gets the order, why it came back, the worker's marked words and a table of the batch. It never sees a verdict, a check report or the hidden checks. It is held to the reserves of an approval (under them: AGY Gemini, or for a too large order Vibe as it is), at most 6 per batch.

**What is written down.** `.handoff/work-orders/decisions.md` (a copy of `<repo>.logs/decisions/<mid>.md`) has per decision why the order was asked about, who decided, the decision and one line of reason. Each question and answer is in `<repo>.logs/decisions/`. A session is a `runs.jsonl` line `<mid>:decision:<round>`, role `coordinator`, with `order`, `batch` and `why`. The record keys, absent until set: `decision`, `decided_by`, `of`, `size`; `results.md` then says `returned or split before: decisions.md says why`.

**Pause and crash.** A pause stops the session and it is asked again. A session cut by a crash is not asked again: a returned piece goes to AGY Gemini, an order not yet tried runs as it is with its own file back, and the files of a half-made split are removed.

**`factory_tool.py reopen-batch <repo>`** takes up a batch that an earlier kit closed: with the milestone in `orders-done`, the batch closed and of this round, a returned order without a decision, a clean tree, no dispatcher running and no `engineering` line in `runs.jsonl` after the last `contractor` line. It moves those order files back from `done/` and sets `orders-ready`. No batch is used up.

## Contractor Lock (macOS only)

Everything lives in `<repo>.logs/contractor/`, which `agy` cannot open. Each attempt has its own sub-folder in `copy/`, `out/` and `proof/`, removed after the attempt. The files of a try that failed only its proof wait outside these folders, in `kept-*` ("Work Orders").

Vibe, the Claude Code backup and the proof, with what they started, are ended within seconds of a pause, a signal or the dispatcher dying (also by SIGKILL), and what they leave running is ended when they exit. Their output is waited for at most 3 seconds after that, so a leftover that holds it open delays nothing. Limit: a process that started its own session, whose parent has already exited and which left the attempt's folder, is not found and keeps running. If the supervising process is itself killed with SIGKILL, its command keeps running.

- **Vibe** gets a copy of the committed files (no protected settings, `.vibe` or links) under a `sandbox-exec` profile. It cannot read the repo, the scenarios or `.factory/`, and besides those folders reads nothing under `/Users` except `~/.vibe/factory-kit` and preferences: your own `~/.vibe` and the Keychain are closed to it. It writes to `~/.vibe/factory-kit` (not its settings, agents, skills, plugins, hooks, prompts or tools), its output folder, temporary folders, and, except for a review or design order, the copy.
- It has no shell, web, MCP or subagent tool. No Mistral API key is passed: the environment is stripped of credentials. Vibe still uses a key stored in the factory's Vibe home, so sign it in with your Mistral plan, not with an API key.
- Work orders can neither read nor write `<repo>.logs/checks/`.
- **The check reading is sealed** further: it cannot write under `/private/var/folders`, Vibe's `logs/` or `vibehistory` in its home, so the check text is not left where a later order can read it. Its temporary files and session record go to its own output folder. An unproven lock skips the reading.
- **Sign-in:** the factory has its own (`VIBE_HOME=~/.vibe/factory-kit`, `VIBE_TOKEN_STORE=file`), in a file only your account can read. Vibe renews it every 15 minutes or so and must be able to save it, which a lock on the Keychain prevents. The factory looks at that file's date, never inside it. Limit: Vibe, so also what steers it, could read that file. A run killed while it renews can lose the sign-in.
- **The proof** runs in a second, fresh export, never in the folder Vibe wrote in, under the product lock, which also blocks the Keychain, `~/.vibe` and the contractor's folders.
- Vibe is started only once its own lock is proven and, for a build, test, test-first or fix, the proof's lock too. The Claude Code backup needs the proof's lock only, so a Claude Code review starts with no lock check.

**The Claude Code backup is not under `sandbox-exec`.** It works in the same kind of copy, and these hold it: only the tools `Read`, `Glob`, `Grep`, `Write` and `Edit` (no shell, web, MCP or subagent); `--permission-mode dontAsk`, with writes allowed in the copy only (nowhere for a review) and reads in the copy only; the product, its scenarios and `~/.factory-kit` also denied by name; `--setting-sources ""`, `--safe-mode`, `--strict-mcp-config` and no session persistence, so no settings, hooks, plugins, skills, `CLAUDE.md` or memory is loaded, from the copy or from above it (the copy holds no `.claude/` either). Admin-managed settings still apply. This relies on Claude Code enforcing its own rules; factory-kit does not probe them.

## Invariants

- A `react` or `web` milestone is accepted, by the run or by `accept`, only with a passed screen review of that commit and round, unless the product's switch is off.
- With `claude_reviews` on: one review per batch and at most one final review per verdict, each bound to its two commits (commits already reviewed are not reviewed again). A review uses no round; its findings send work back at most once per verdict, and so do broken code rules found before it.
- The reviewer never sees the hidden checks.
- Critical and sensitive orders stay with AGY: with `claude_orders` on, `Claude Code` builds neither, not after a failure and not as the backup for an absent Vibe. With it off, the backup does not look at `critical`.
- Engineering only asks for a state: `research -> research-done | needs-clarification`, `ready-for-engineering | ready-for-shop | rejected -> delivered | needs-clarification | orders-ready`, and `orders-done -> delivered | needs-clarification | orders-ready`. The Client ignores every other edit to `.handoff/milestone.json` (accepting a milestone, rounds, baseline, last verify), logs `record-restored`, and writes its own record back. To change a milestone by hand, use `factory_tool.py` or `dispatcher.py reset`, not that file.
- Engineering NEVER edits `docs/charter.md`, `docs/spec.md`, pre-existing tests, protected agent configs (`.claude/`, `.gemini/`, `.agents/`, `.git/`), or `.factory/`.
- No deploy/provisioning commands or `npx -y` / `--yes` in `app.json` or `package.json`.
- Worker-writable `.handoff/` files are read with `O_NOFOLLOW | O_NONBLOCK` + regular-file checks and written with random `mkstemp` + `os.replace`.

## Runtime Isolation (`agy_guard.py`)

In headless mode on macOS, `dispatcher.py` runs `agy` inside a fail-closed Seatbelt (`sandbox-exec`) profile generated by `agy_guard.py` and only enables unattended Turbo flags (`--dangerously-skip-permissions --mode auto`) when that sandbox (or an explicit `--worker-wrapper`) is active.

- **Blocked (read & write):** `<repo>.scenarios/`, `<repo>/.factory/`, `<repo>.logs`, unrelated projects under `$HOME`, browser data, iCloud/CloudStorage, `~/.claude`, `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.config/gcloud`, `~/.netrc`, `~/.codex`, `~/.vibe`, and `/System/Volumes/Data` aliases for `$HOME` and denied paths. Escape helpers (`launchctl`, `open`, `osascript`, `at`, `batch`, `crontab`), `appleevent-send`, `lsopen`, `job-creation`, and moving pinned parent directories are also denied.
- **Accessible:** `<repo>` (read/write, including commits and branches such as `factory/<mid>`), `~/.gemini` (read; write only for `agy`'s own state, see below), temp dirs and `/dev`, `~/Library` and `~/Applications` (read-only for toolchains, minus sensitive paths above), and `~/Library/Keychains` (read-only, write-denied for `agy` OAuth).
- **Git settings are read-only:** `.git/config*`, `.git/hooks`, `commondir`, submodule folders and any nested `.git`. Git starts programs named there, and the Client runs git outside the lock. So `git config`, `git worktree add`, `git submodule add` and branch tracking fail for Engineering. The Client's own git calls also switch off `core.fsmonitor`, hooks, commit signing and submodules.
- **A repository moved in is refused, not prevented:** the lock sees the name that is renamed, not what is inside, so locked code can make a repository in a temp folder, move its folder into `<repo>` and add it as a submodule; plain `git status` then runs the programs it names. After every `agy` session and every command the Client runs locked, and at each step of a run and at `verify`, `nested_repos.py` moves every nested `.git` to `<repo>.logs/set-aside/` and the run stops at `needs-user`. Every git call on the Factory's side also sets `core.fsmonitor=false`, `core.hooksPath=/dev/null`, `diff.ignoreSubmodules=all`; after starting the app by hand, run `nested_repos.py <repo>` first. Still open: your own plain git, an editor's included, between the moving and that check, and a process a locked run leaves behind that moves one in later. A nested repository of your own (a submodule, an editable install with a `.git`) is set aside too.
- **Antigravity settings are read-only:** in `~/.gemini`, `agy` writes only `antigravity-cli/{brain,cache,conversations,crashes,implicit,log,media_cas,presence,scratch}` and its summary, log and id files. MCP servers, plugins, skills, settings and helper programs stay as you left them, because your own unlocked `agy` loads them later. Install or update plugins such as craft-kit yourself, outside a run. The desktop app's folder (`~/.gemini/antigravity`) is not readable.
- **The product's build, tests and app run locked too:** `/verify` and the dispatcher start `build`, `suite`, `start` and `cli` from `.handoff/app.json` in a stricter lock (no `~/.gemini`, no Keychains) without your credentials. Hidden checks get `FACTORY_APP_CLI` as a script that applies that lock; they must not start the app's files directly. If the lock cannot be prepared on macOS, nothing runs. On other systems, or with `--no-agy-sandbox` (`factory_tool.py verify --no-sandbox`), they run without a lock. With `--worker-wrapper`, that wrapper is the lock, and it must keep the git settings above read-only itself. The trial of new hidden checks cannot close such a wrapper around its copy, so it runs no product then ("Testing the Hidden Checks").
- **Client sessions:** each `claude -p` step can only read and write files (no shell), and writes only its own: `docs/spec.md`, the milestone's scenarios folder, or `.handoff/answers.md` plus the spec. It loads no project settings or hooks. The check correction is one of them: it reads only the charter, the spec and the milestone's scenarios folder, and writes only that folder. The Claude Code backup of a work order is held more tightly (see "Contractor Lock").
- **Canary gate:** before the first headless run against a repo/profile/version fingerprint, run `agy_guard.py canary <repo>`. `dispatcher.py` refuses to start `agy` if the free probe fails or the canary record is missing (unless `--skip-canary` or `--no-agy-sandbox` is passed).
