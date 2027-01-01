---
name: dispatch
description: "Start, read, pause, resume, or reset the factory-kit 1.11.1 autonomous loop that coordinates Client research briefs/specs/clarifications/scenarios/verification with the external Engineering Orchestrator via .handoff/, supports launchd, tracking, a live run panel, staffing reserves and the Vibe contractor. Use when an approved charter must run unattended, be paused, or stopped halfway."
argument-hint: "run|status|reset|pause|resume <repo> [--slug <slug>] [--mode headless|interactive]"
effort: low
---

# dispatch (`factory-kit` 1.11.1)

`dispatcher.py` is a plain Python loop (no LLM in the loop itself) that runs the **Client** side of the Factory (`Claude Code`: optional research briefs, spec, clarifications, hidden black-box scenarios, verification, accept/reject) and invokes the **Engineering Orchestrator** (`agy`) as a single opaque call per round via `.handoff/`.

**Role boundary:** `Claude Code` never assumes, assigns, or supervises internal Engineering roles, models, or stages. The Engineering Orchestrator owns all architecture, design, review, decomposition, implementation, and testing decisions. The one exception: with a switch of "Less work for AGY" on, the end of the brief says which work someone else does.

**A session that runs the Factory for the user reads [references/playbook.md](references/playbook.md) at every start:** how to step through a run, what it may do without asking, and what it always asks.

`<skill-dir>` below is this skill's folder. Protocol details: `<plugin-root>/docs/protocol.md`. Migration from pre-1.0: `<plugin-root>/docs/portage.md`.

## State Machine

```
[research -> research-done ->] spec -> scenarios -> ready-for-engineering <-> needs-clarification -> delivered -> accepted | rejected -> needs-user
ready-for-engineering | ready-for-shop | rejected | orders-done -> orders-ready -> orders-done
orders-done -> delivered | needs-clarification
delivered -> orders-done   (with claude_reviews on: the code rules or the final review)
orders-done | rejected | needs-user -> delivered   (factory_tool.py deliver)
```

- **`research`** *(optional)*: `agy` investigates `.handoff/research-brief.md` without editing product code, writes `.handoff/research.md`, and transitions to `research-done` (or `needs-clarification` if blocked).
- **`research-done`**: advances automatically to `spec`.
- **`spec`**: `claude -p` (`opus`, `high`) writes `docs/spec.md` (`R1..Rn`, purely behavioral; grounded in `.handoff/research.md` if present).
- **`scenarios`**: `claude -p` (`sonnet`, `medium`) writes hidden checks in `<repo>.scenarios/<mid>/` (at most 12; a refused `scenarios.json` gets one retry with the error). With the check reader on (off by default), Vibe then reads the checks against the spec, and after doubts `claude -p` (`sonnet`, `medium`) corrects or dismisses them; it never holds the run (`protocol.md`, "Check Reading"). With `autonomy` on, one session of Claude Code then tests the new checks (`protocol.md`, "Testing the Hidden Checks"). Commits `docs/spec.md`, snapshots tamper baseline, writes `.handoff/brief.md`.
- **`ready-for-engineering` / `rejected`**:
  - In `headless` mode (default): runs the macOS Seatbelt sandbox check (`agy_guard.py`) and canary verification gate, checks that AGY Gemini has enough left (see Staffing), invokes `agy -p ... --no-server --output-format json` in unattended Turbo mode (`--dangerously-skip-permissions --mode auto`, enabled **only** when the Seatbelt sandbox or an explicit `--worker-wrapper` is active) with credential-stripped environment (`worker_env`), reloads `.handoff/milestone.json` on exit `0`, and preserves `needs-clarification` (when `.handoff/questions.md` exists) or advances to `delivered`.
  - In `interactive` mode: stops with exit `0` and prints the handoff brief path so you can invoke `/craft` or `/remediate` in Antigravity.
- **`orders-ready`**: the script runs the work orders one at a time with Vibe, or with Claude Code (Sonnet) as its last backup (see Staffing; never a `design` order) (locked copy, checks, proof, commit; for `test-first` the new tests must fail; in a `build` or `fix` with `unittest` or vitest, a wrong test written after the milestone started may be corrected, only with Claude Code's approval), then writes `.handoff/work-orders/results.md` and sets `orders-done`. Order steps do not count toward `--max-steps`. Engineering writes orders only when a contractor is offered; with the contractor off, the script returns any order it finds. A dirty tree refuses the whole batch (`commit your work first`). Sensitive work never reaches Vibe; an order too large for one try, or returned by Vibe, may be split or tried once more on a short Claude Code decision (`protocol.md`, "Returned Orders"; `.handoff/work-orders/decisions.md` says what was decided). With `claude_reviews` on, `Claude Code` reviews the batch's commits before it closes; with `claude_orders` on, an order Vibe failed may go to `Claude Code` first.
- **`orders-done`**: a new `agy` call checks every change and finding, does what came back undone, then delivers (or writes a next batch; 3 per round, and a batch counts as used however the milestone left `orders-ready`; a third batch of work in one round gives the notice `third-batch` and still runs, its reason should be in `.handoff/check-report.md`, and a batch of `design` orders only does not count). It starts a **new conversation** and works from files, and later calls of the milestone go on in that one; only a batch of `design` orders alone goes on in the conversation that asked. Such a check writes `.handoff/check-report.md`, copied to `<repo>.logs/agy-checks/` (notice `agy-check`): read it after the step. The table of `agy`'s jobs: `protocol.md`, "AGY's Jobs".
- **`needs-clarification`**: `claude -p` (`opus`, `high`) answers `.handoff/questions.md` into `.handoff/answers.md` (amending `docs/spec.md` if needed) **without burning a rejection round**, or escalates to `needs-user` if the answer starts with `NEEDS-USER:`.
- **`delivered`**: with `claude_reviews` on, a script first applies the code rules (broken: back to `orders-done` once, before any review session), then `Claude Code` reviews the milestone's commits: all of them the first time in a round, only the new ones after a verdict that left the round as it was. Must-fix findings put it back to `orders-done` (job `review-fixes`, no round used). Then it runs `factory_tool.py verify` (tamper check, `package.json`, `app.json`, quality ratchets, full test suite, hidden scenarios).
  - PASS + clean tree on a `react` / `web` product with no screen review of this commit and round (switch on) → state `stopped`, exit 0, notice `screen-review`, milestone still `delivered`. The supervising `Claude Code` conversation does step 3 of the `verify` skill, then starts the run again.
  - PASS + clean tree otherwise → regenerates `docs/map.md`, appends `.handoff/quality.csv`, commits `Factory-Accepted: <mid>`, marks `accepted`, and loops to the next milestone until all milestones are `done`.
  - FAIL, with `autonomy` on, of a check that also failed at another commit → a session of Claude Code compares it with the spec first. A corrected check is verified again at once: no round, no `agy` call.
  - FAIL → writes observable-only `.handoff/verdict.md` and rejects back to Engineering (up to `max_rounds`, then `needs-user`).

## What a run records and when it stops

`.factory/runs.jsonl` has one line per session:

- **Claude Code steps:** `tokens` (`input`, `output`, `cache_read`, `cache_write`) and `cost_usd`, from the `claude -p` result. The cost is Claude Code's own estimate, not a bill. A stopped or timed-out session has none.
- **Engineering steps:** `job` names the row of `agy`'s jobs table (`research`, `design`, `review-fixes`, `design-answer`, `check`, `remediate`). `tokens` is this step's share of `agy`'s total, `tokens_total` that total for the conversation so far. Both cover the main conversation's input and output only, with no cache reads or helper agents (`tokens_scope`). `tokens` is null when an earlier total of a resumed conversation is missing, and a step that follows a failed one includes its tokens.
- **Engineering quota:** `quota_start` and `quota_end`, every window of `agy usage --json` before and after the step.
- **Test approvals:** one line `<mid>:test-approval:<round>` (role `test-approver`, `claude`, `sonnet`, `medium`) per session that judged a corrected test; `why` is `corrected` or `refused`.
- **Contractor attempts:** one line per finished order attempt, with `role: "contractor"`, the backend that did it, `order`, `batch` and `why`. A try whose only fault was the code rules may get a second session in the same try; its line then has `rules_found`, and its tokens and minutes cover both. A Vibe that cannot be asked writes no line here, only `~/.factory-kit/vibe-ledger.jsonl` and `notify.log`.
- **Check reader:** one line `<mid>:check-reading:<round>` (role `check-reader`, `vibe`, `mistral-5-flash`, `high`) and, after doubts, one `<mid>:check-fix:<round>` (role `client-qa`, `claude`, `sonnet`, `medium`). Vibe's doubts and Claude Code's answer stay in `<repo>.logs/checks/<mid>/`.
- **Check tester** (with `autonomy` on): one line `<mid>:check-trial:<round>` per test of new checks and `<mid>:check-twice:<round>` per look at a check that failed twice (role `check-tester`, `claude`, from the `checks` setting).
- **Claude Code reviews:** one line `<mid>:review:<round>` (role `reviewer`, `claude`), failed sessions too.

The dispatcher stops, writing nothing more, if the repo folder is replaced or removed, or if `.factory/record.json` is changed by anything else. So pause a run before `factory_tool.py answer`, `accept`, `reject` or `dispatcher.py reset`. `factory_tool.py init` refuses a folder whose lock a dispatcher holds.

`prepare`, `answer` and `reject` write `.handoff/brief.md` anew: a note of yours that must stay in it goes in `<repo>/.factory/note-<mid>.md` (behaviour only), which is copied into every new brief of that milestone.

## Commands

```bash
python3 -I <skill-dir>/scripts/factory_tool.py request-research <repo> (--brief-file FILE | --question TEXT)
python3 -I <skill-dir>/scripts/factory_tool.py answer <repo> (--answers-file FILE | --text TEXT) [--scenarios-dir DIR] [--on-word TEXT] [--critical no]
python3 -I <skill-dir>/scripts/factory_tool.py prepare <repo> [--scenarios-dir DIR] [--on-word TEXT] [--critical no]
python3 -I <skill-dir>/scripts/factory_tool.py add-fix <repo> --outcome TEXT --faults FILE [--critical no] [--on-word TEXT]
python3 -I <skill-dir>/scripts/factory_tool.py standing-go <repo> --word TEXT --covers spec-gaps[,locked-tests] [--hours N]
python3 -I <skill-dir>/scripts/factory_tool.py standing-go <repo> (--show | --end)
python3 -I <skill-dir>/scripts/agy_guard.py check <repo> [--scenarios-dir DIR] [--agy PATH] [--json]
python3 -I <skill-dir>/scripts/agy_guard.py canary <repo> [--scenarios-dir DIR] [--agy PATH] [--model gemini-4-hydrogen-low]
python3 -I <skill-dir>/scripts/factory_tool.py screen-review <repo> (--pass SUMMARY [--smaller FILE] | --faults FILE)
python3 -I <skill-dir>/scripts/factory_tool.py deliver <repo> [--saved-data no | --saved-data-checked TEXT] [--on-word TEXT]
python3 -I <skill-dir>/scripts/factory_tool.py asked <repo> --question TEXT --recommended TEXT [--picked TEXT]
python3 -I <skill-dir>/scripts/factory_tool.py asked <repo> --count
python3 -I <skill-dir>/scripts/track.py hand-over <repo> [--start COMMAND]
python3 -I <skill-dir>/scripts/dispatcher.py run <repo> [--slug SLUG] [--mode headless|interactive]
    [--scenarios-dir DIR] [--claude PATH] [--agy PATH] [--agy-model MODEL] [--agy-fallback-model MODEL]
    [--agy-effort EFFORT] [--agy-settings FILE] [--worker-wrapper CMD] [--no-agy-sandbox] [--skip-canary]
    [--vibe PATH] [--min-quota F] [--hold wait|exit] [--max-steps 40] [--step-timeout-s 1800]
python3 -I <skill-dir>/scripts/dispatcher.py status <repo>
python3 -I <skill-dir>/scripts/dispatcher.py pause <repo>
python3 -I <skill-dir>/scripts/dispatcher.py resume <repo>
python3 -I <skill-dir>/scripts/dispatcher.py stop-after-step <repo> [--cancel]
python3 -I <skill-dir>/scripts/dispatcher.py reset <repo>
python3 -I <skill-dir>/scripts/staffing.py show <repo>
python3 -I <skill-dir>/scripts/staffing.py contractor on|off <repo>
python3 -I <skill-dir>/scripts/staffing.py check-reader on|off <repo>
python3 -I <skill-dir>/scripts/staffing.py screen-review on|off <repo>
python3 -I <skill-dir>/scripts/staffing.py claude-reviews|claude-orders|screen-tests|fresh-after-design on|off <repo>
python3 -I <skill-dir>/scripts/staffing.py less-agy on|off <repo>
python3 -I <skill-dir>/scripts/staffing.py autonomy on|off <repo>
python3 -I <skill-dir>/scripts/capacity.py show
python3 -I <skill-dir>/scripts/capacity.py vibe-clear
```

`--min-quota F` sets both AGY Gemini reserves for this run (share left, 0 to 1). `--hold wait` (default) waits in the process and goes on by itself; `--hold exit` exits 0 at once. `--vibe` (or `FACTORY_VIBE`) names the Vibe program. A pause, a signal or the dispatcher dying ends Vibe, the Claude Code backup and the proof within seconds (limits: "Contractor Lock" in `protocol.md`). If the run stops at `needs-user` because an interrupted write was not undone, compare the paths under `applying` in `.factory/record.json` with `git -c core.fsmonitor=false -c core.hooksPath=/dev/null -c diff.ignoreSubmodules=all status`.

A run that stops at `needs-user` because repositories inside the product were set aside: locked code moved them in. Do not move them back. The message names where each `.git` went.

`pause` stops a running work order within seconds. `stop-after-step` lets the step that runs finish, a work order or review included, then ends the run (state and notice `stopped`, exit 0, no failure counted); a waiting run stops within seconds. It is refused with exit 2 unless the run is `running` or `sleeping`, and `--cancel` takes it back. Start the run again to go on. A request still pending when a run ends by itself (`waiting`, `needs-user`, `--max-steps`) is dropped by the next start; after a failed step or a crash it stays.

## Changing the kit in the middle of a milestone

Only on the user's word. The way back is the backup, never the old kit on a record that the new one has written.

1. Pause the run and wait for it to stop. Back up the product's `.factory` and `.handoff`, the scripts that start and guard the run, and `staffing.json`.
2. Copy the new plugin to a folder of its own and have the user install the kits. Try it on a copy of the product, with `<skill-dir>` the new copy's skill folder here and in step 4: `python3 -I <skill-dir>/scripts/carry_over_trial.py <repo> --work <empty-dir>`. It takes a product in `orders-done` with its batch closed, spends nothing and never opens the hidden checks.
3. Put every line written into `.handoff/brief.md` by hand into `<repo>/.factory/note-<mid>.md`, and the same text in `brief.md` in place of the old lines. Run the trial again until every line says `ok`.
4. `python3 -I <skill-dir>/scripts/factory_tool.py allow <repo> --present --reason TEXT` excuses what a newer code rule finds in code that is already there. It refuses while a `secret` blocks: each needs its own `allow` with its key.
5. With returned orders of a closed batch that nobody has decided about, `python3 -I <skill-dir>/scripts/factory_tool.py reopen-batch <repo>` takes them up before AGY Gemini's next step (the trial shows it first).
6. Point the run's scripts at the new kit, check the lock with `agy_guard.py check <repo>`, and run one step at a time (`--max-steps 1`), with a report after each.

## Staffing

Fixed rules, no model, decide who works from what AGY Gemini, Claude Code and Vibe have left (Claude Code also stands in for Vibe, below); AGY Claude is shown but has no rule. The rules are in `<plugin-root>/docs/how-it-works.md`. A low or unreadable AGY Gemini or Claude Code capacity holds that one's own sessions (not when both its reserves are 0). A work order still goes to Vibe while AGY Gemini is low or unreadable, and comes back to AGY Gemini when Claude Code cannot stand in. A hold shows as state `sleeping`, message `paused: <reason>`, notices `hold` and `resumed`.

### Less work for AGY

Four switches per product, **all off by default**, switched on or off only on the user's word. `less-agy on|off` sets all four. With all off, runs behave as in the version before, except that an order may carry the `critical` key (craft-kit's rule to read less holds anyway).

| Switch (command) | What moves |
|---|---|
| `claude_reviews` (`claude-reviews`) | A `Claude Code` session reviews each batch of commits, and the milestone after delivery (the whole of it first; after a verdict in the same round, only the new commits), in place of AGY's own auditors. A script sends broken code rules back before it. Needs no contractor |
| `claude_orders` (`claude-orders`) | An order Vibe failed, marked `"critical": false`, goes to `Claude Code` instead of AGY. Needs the contractor |
| `screen_tests` (`screen-tests`) | AGY orders component tests for screens from Vibe (a line in the brief only). Needs the contractor |
| `fresh_after_design` (`fresh-after-design`) | The answer to a design check by the contractor starts a new AGY conversation |

AGY learns this from the last section of `.handoff/brief.md`, "Who does what in this milestone", which needs craft-kit 0.11.0. Reviews and handed-over orders spend the user's `Claude Code` week and **hold the run** at its reserves. `claude_backup` does not govern them. `Claude Code`'s builder is held by permission rules, with no system sandbox and no shell or network tool. A fault that AGY's auditors would have caught may slip through: the review looks once, and AGY's fix of a final finding is not reviewed again. **Nothing has been tried with real sessions.**

The `less_agy` block of `staffing.json` sets the reviewer and an optional limit. `milestone_limit` is a share of AGY Gemini's week (0.30 is 30 points; `null`, the default, is no limit) and works with the switches off too. It is checked before each AGY step of a headless run: state `stopped`, notice `agy-limit`, exit 0. It counts what `runs.jsonl` could read, and a step that has started can pass it.

**Switching it on and off:**

1. Between two milestones: install both kits and point the run's scripts at the new factory-kit copy ("Changing the kit"), on the user's word.
2. `staffing.py less-agy on <repo>`, optionally with a `milestone_limit`. `staffing.py show <repo>` says what is on.
3. Off again: `less-agy off`, or one switch by name. It holds from the next step: the brief loses the lines and AGY's auditors come back. An order already handed to `Claude Code` still ends there, and AGY still answers a final review that sent work back.
4. Back to the old kit: only between milestones, with no `critical` key in a waiting order (the version before refuses it).

**The contractor, before switching it on** (tell the user both, every time):

- **Keep pay-as-you-go off at Mistral** (console.mistral.ai). factory-kit cannot switch it off. The user also signs Vibe in once for the factory, with the Mistral plan and not with an API key: `mkdir -p ~/.vibe/factory-kit && VIBE_HOME=~/.vibe/factory-kit VIBE_TOKEN_STORE=file vibe --setup`. Without it Vibe is not called.
- **The product's committed files go to Mistral**, as git stores them and never as they are on disk, and only for a product where the contractor is switched on. Switch it on or off only on the user's word.

It needs macOS, a `vibe` installed outside the home folder (the lock hides `/Users`), and an Engineering that writes work orders (`craft-kit` 0.4.0, 0.5.0 for `design` orders and 0.7.0 for `test-first`; none is released yet).

**The check reader, before switching it on** (`check-reader`; tell the user, every time): it sends `docs/spec.md` and the hidden checks of each milestone to Mistral. It is a consent of its own, separate from `contractor`, off by default, and switched on or off only on the user's word. The pay-as-you-go and sign-in rules above hold for it too. It costs one Vibe session per milestone and at most one Claude Code session more. A signed-out Vibe opens no sign-in page for it: the notice says so and the checks go unread.

**Claude Code as last backup** (on by default, only where the contractor is on). When Vibe cannot be asked, AGY Gemini has under 35% of its week and Claude Code over 50% and over its weekly reserve (5-hour limit not under its reserve), a `claude -p` session (`sonnet`, `medium`) does a written order, on the user's Claude Code allowance. Same copy folders, change rules, proof, commit and marked text as Vibe; it is held by permission rules, not `sandbox-exec` ("Contractor Lock" in `protocol.md`). A failed session returns the order. With `claude_orders` on, it builds only an order marked `"critical": false`. `"claude_backup": false` switches it off.

**Who approves a corrected test** (only where the contractor is on): a `claude -p` session (`sonnet`, `medium`) that changes nothing, on the user's Claude Code allowance and held to its reserves (25% of the week, 20% of the 5-hour limit, unless changed). Under them nothing is approved: the test stays and the batch goes on, without a hold. At most 3 per batch, one per order (`protocol.md`, "A Faulty Test").

**Change reserves** by editing `~/.factory-kit/staffing.json`, on the user's word. Missing keys take these defaults; a file that is not valid gives all defaults with the contractor, the check reader, the four switches of "Less work for AGY" and `autonomy` off.

```json
{"version": 1,
 "reserves": {"agy": {"weekly": 0.20, "five_hour": 0.15}, "claude": {"weekly": 0.25, "five_hour": 0.20}},
 "milestone_points": null, "claude_backup": true, "vibe_auto_sign_in": true,
 "contractor": {"model": "mistral-5-flash", "thinking": "high", "design_thinking": "max", "max_turns": 80, "max_tokens": 8000000, "time_limit_s": null},
 "claude_code": {"time_limit_s": null, "max_decisions": 6},
 "less_agy": {"review_model": "sonnet", "review_effort": "high", "review_time_limit_s": 1800, "milestone_limit": null},
 "checks": {"model": "opus", "effort": "medium"},
 "unattended": {"fixes_in_a_row": 1, "go_hours": 24, "go_max_hours": 72},
 "products": {"/absolute/path/to/product": {"contractor": true, "check_reader": false, "screen_review": true,
   "claude_reviews": false, "claude_orders": false, "screen_tests": false, "fresh_after_design": false,
   "autonomy": false}}}
```

`screen_review` is on by default, also with no entry, an older file or an invalid one; it sends nothing anywhere. Switch it off (`staffing.py screen-review off <repo>`) only on the user's word.

A reserve is the share that must stay unused. Both reserves of a worker at 0 switch its check off (the way out if `claude -p /usage` can no longer be read). `milestone_points` is what a new milestone is expected to cost in AGY Gemini's week (0.11 is 11%); `null` means measured from the last accepted ones. `time_limit_s` is the time one order attempt gets: `null` means 1,800 s for a `test` or `test-first` order and 1,200 s for the rest, also when Claude Code stands in as backup, and a number holds for every kind. Orders go to `mistral-5-flash` on `high`. A `design` order (a check of a written design) uses `design_thinking` only on exactly `mistral-5-flash`, else `thinking`, and when Vibe is not available it goes back to Engineering, never to Claude Code; its whole answer is in `.handoff/design-review.md` (`protocol.md`, "Work Orders"); `mistral-5-nano` is not used for building (too weak, user's decision of 2026-12-26). Without a `thinking` key, a Nano model runs on `low`. Mistral refuses `medium` for both: Vibe would then count as unavailable and every order would go back to AGY Gemini.

`claude_code.time_limit_s` limits each Claude Code session on an order (the backup, the approval of a corrected test, the decision about a piece); `null` means the order's own time. `claude_code.max_decisions` is how many decisions one batch may ask for. A try that stops at our own limit gives a `limit-hit` notice naming the setting and its value (`max_tokens` counts cached re-reads), and `track.py report` counts them. A name that is no setting is reported (`staffing.py show`, on stderr, and a notice) and ignored.

`checks` is the model and effort of the Claude Code session that tests hidden checks (with `autonomy` on). `unattended` holds how many fix milestones may follow each other without the user's word (`fixes_in_a_row`), and how long a standing go lasts, by default (`go_hours`) and at most (`go_max_hours`).

**Sign-in.** When `state.json` has a non-empty `signin` (`agy`, `vibe`), give the user the command in `message` (`agy login`, or the factory's Vibe command). The user signs in; the run then goes on by itself within 30 seconds, with no `resume`. For Vibe the run first opens Mistral's page in the browser by itself (notice `sign-in`): only what that page asks for is left to the user. Never fill in or approve that page yourself.

**Clear a Vibe stop.** `capacity.py show` says why Vibe is not asked and until when. Most stops end by themselves; one about the sign-in ends when the user has signed in again with the command it shows (a waiting run notices within 30 minutes). A stop about money (any pay-as-you-go wording), or about an unreadable `capacity.json`, lasts until `capacity.py vibe-clear`: check first that pay-as-you-go is off.

## Autonomy

A switch of its own, **off by default**, apart from `less-agy`: `staffing.py autonomy on|off <repo>`, only on the user's word. On, the supervising `Claude Code` session takes the routine steps itself and reports afterwards; the two lists are in [references/playbook.md](references/playbook.md). With it on, the run also tests new hidden checks before Engineering starts and looks at a check that failed twice; each is a session of Claude Code (`checks` setting). With it off, the run does neither.

- **`add-fix`** adds a milestone that only repairs faults of the latest accepted one, next in line (`protocol.md`, "Fix Milestones").
- **`standing-go`** keeps one word of the user for a set time: with `--critical no`, `prepare` and `answer` then take a changed spec (`spec-gaps`) or changed tests (`locked-tests`) (`protocol.md`, "Standing Go").

- **`deliver`** marks the milestone `delivered`, so that the next run has it checked. It needs the switch or `--on-word "<what the user said>"`, and refuses a dirty tree, changed locked files, a bad `app.json` or a broken code rule whatever is said. Three cases, told apart by the record:
  - *A cut-off delivery* (`orders-done`): a batch of this round closed, `delivery.md` naming the milestone and, with `check-report.md`, newer than the last work order, and a commit that is not an order's. So it needs a round in which the contractor worked.
  - *An own fix* (`rejected`, or `orders-done` with must-fix findings owed): a commit after the judged one. Without `--on-word` also `--saved-data no` or `--saved-data-checked TEXT`, and every `Critical:` line of `docs/architecture.md` and `.handoff/delivery.md` says `no`, with at least one present.
  - *One extra check* (`needs-user` after a rejection of this round): as an own fix, and without `--on-word` only once per milestone, after a verify that failed on the code rules alone, and not while a question waits for the user.
- **Locked files** changed, with the switch on (`docs/spec.md` counts only at `prepare` after the handover): `answer` and `prepare` refuse without `--on-word` or a standing go that covers the change, and the run stops before it writes the hidden checks or answers a clarification. Each would take a new baseline. Ask the user, then give `--on-word TEXT` to the command that refused, or to `factory_tool.py answer <repo> --text TEXT` when the run stopped.
- **`screen-review --pass ... --smaller FILE`** keeps faults that do not block in `<repo>.logs/reviews/` and logs the pass.
- **`asked`** logs a question put to the user (also while a run is on); `asked --count` gives the number per milestone and how often the recommendation was followed.

The log is `<repo>.logs/autonomy.jsonl`. `--on-word` and `--saved-data-checked` are statements that are logged, not proven. No script sees a raised limit, a push, or what a fix really touches.

## Hand-over page

`track.py hand-over <repo>` prints where the product stands (state, who is waited for, the next command, open findings, switches and limits, allowances, readings per step, questions and unasked actions) and writes it to `<repo>.logs/hand-over.md`. It holds ids, counts, states, times, paths, your own start command and the kit's own words, never a finding's or a message's text. `--start '<command>'` keeps how this product's run is started (one line, without `--max-steps`; the page adds `--max-steps 1` at its end, so a wrapper script must pass its arguments on). Allowances are lower bounds, and Vibe's week is only on Mistral's page.

**From a hand-written hand-over page:** run it once with `--start`, and compare the two pages. General rules are in the playbook. Move what is about the product into the product (charter, `.factory/note-<mid>.md`). Keep in a short note only what the kit cannot know: the user's own stop limits, their usage screenshots and open decisions. Then stop updating the old page.

## Background (`launchd`), Tracking, and Run Panel

- `launchd.py`: `python3 -I <skill-dir>/scripts/launchd.py install|uninstall|status|resume <repo> --slug <slug>`
- `track.py`: `python3 -I <skill-dir>/scripts/track.py summary|wait|report <repo> [--json]`
- Run panel: `/factory-panel [repo]` opens automatically on `track.py wait` and talks to `pause`/`resume`. The panel and `track.py report` show the share used of AGY Gemini, AGY Claude and Claude Code (no figure for Vibe), why the current one works, whether Vibe could be asked, and who did what. The Vibe line is as of the last decision, not a live check; `capacity.py show` gives what is remembered now. When no batch is left in the round it reads `not offered: no batch of work orders is left in this round, offered again in the next round or milestone`: nothing is wrong with Vibe.
- The background agent keeps the Mac awake while it works, not during a hold. It runs its own copy of this skill: run `launchd.py install` again to move it to a new version.
- Do not go back to 1.0.2 while a milestone is in `orders-ready` or `orders-done`: it stops at `needs-user`.
