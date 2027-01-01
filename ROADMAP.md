# Roadmap

> Planned 2026-11-04. Updated 2026-11-05: the planned `sdlc-kit` shipped as the developer family
> inside `dev-kit`, next to a new campaign family (`campaign-kit`). Updated 2026-11-07: the nine
> cognitive-load options (`docs/ai-sdlc/cognitive-load.md`) shipped across the kits and a new
> `focus-kit`. Updated 2026-11-13: kit routing hooks shipped in dev-kit 1.5.0 and campaign-kit
> 0.5.0, so coding tasks reach the kits without a slash command.

## Developer family (was: sdlc-kit) — `dev-kit` 1.1.0

**Goal:** the planner / worker / integrator workflow from
[whisk-studio's `AGENTS.md`](https://github.com/adrienLamoureux/whisk-studio/blob/main/AGENTS.md)
becomes installable in any repo, with cheap agents doing the reading and writing.

- [x] Skills in `dev-kit` rather than a new plugin, so model routing (`pick-model`) and the
      workflow ship together:
  - `plan` (was `plan-slices`): scout → planner → `plan.md` with frozen contracts, slices
    owned by path, gates, merge order; `plan_tool.py check` proves parallel slices are disjoint.
  - `implement` (was `work-slice` + `integrate-slices`): waves of workers, a checker per wave
    (gates, ownership, contract drift), integration gates in merge order, regressions first.
  - `review`: an Opus judge reads the diff against the plan; `changes-required` loops back to
    `implement … fix`.
  - `investigate` (was `investigate-first`): read-only reproduction, three ranked hypotheses
    with `path:line` evidence, smallest experiment.
- [x] Repo-agnostic: gates come from `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, CI and
      package scripts, never hard-coded.
- [x] Model and effort routing: Sonnet medium/high executes and checks, Opus medium/high/xhigh
      plans and judges; `pick-model` advises on effort too.
- [x] `claude plugin eval` suite (trigger and outcome cases, one should-not-fire).
- [x] Listed in `marketplace.json` and the README.
- [ ] Run the eval suite once and tune descriptions on its results (`skill-creator`).
- [ ] Trim whisk-studio's `AGENTS.md` to its repo-specific rules (stack map, Cognito, slice
      templates, gates) and point it at `dev-kit`.
- [x] 1.3.0: orchestrating turns at `effort: medium`, checker and scout without `CLAUDE.md`,
      shorter descriptions, `/goal` line after plan approval, one-call advisor rule.
- [x] Re-run `prototypes/ai-sdlc/trial.sh` on 1.3.0: passed, `approve`, USD 0.84 against 0.78
      on 1.2.1 (one run each). No saving shows on this S ticket: the repo has no `CLAUDE.md`.
- [ ] Measure 1.3.0 where the savings apply: an M ticket in whisk-studio (its `CLAUDE.md`
      imports an 8 KB `AGENTS.md`), and an interactive Opus session at high effort.
- [ ] Try the `/goal` implement → review → fix loop headless, and a Sonnet session with
      `--advisor opus`, and keep whichever is cheaper per approved ticket.
- [ ] Optional: `isolation: worktree` for parallel slices that cannot be made path-disjoint.
- [ ] Optional `eval-agent` skill: scaffold a golden set and an eval runner for a repo with an
      LLM agent (modelled on whisk-studio's planned `backend/evals/`).
- **Done when:** `claude plugin install dev-kit@adrien-skills` works in
  [whisk-proto-gcp](https://github.com/adrienLamoureux/whisk-proto-gcp), and a ticket there goes
  plan → implement → review using only the plugin.

## Campaign family — `campaign-kit` 0.1.0

**Goal:** objectives that cannot be planned up front (coverage, latency, migrations, backlogs,
research) run as a resumable ReAct loop with measurable done criteria.

- [x] `interview`, `execute`, `review`, and `campaign` (the loop), with a strategist, runners,
      a checker and a judge; `campaign_tool.py next` drives and resumes the loop and sets the
      judge's effort from the round's results.
- [x] Guardrails default to no outward-facing actions; checkpoints configurable per campaign.
- [x] `claude plugin eval` suite.
- [ ] Run a real campaign end to end (candidate: raise test coverage in whisk-studio) and
      tune round sizes and judge effort thresholds on what it costs.
- [ ] Publish the campaign status with `project-artifact` automatically at each checkpoint
      when installed.
- [x] 0.3.0: the checker no longer reads `formats.md` each round; `/goal` line for unattended
      campaigns; plain `/goal` suggested for single-condition objectives.
- [x] Headless trial (`prototypes/campaign-kit-trial/`): 4 modes x 2 batches. It found that the
      checker and orchestrator chained shell commands and a runner resolved the run folder
      against the wrong root; 0.3.0 adds the one-command rule and absolute `DIR`. Completion
      went from 1 of 4 runs to 4 of 4.
- [x] `/goal` launcher with a status line from `campaign_tool.py next`; the judge's bounded Opus
      escalation for a failing lane (`"model": "opus"`, checked by the tool). Trial batches 3-4:
      both work end to end; neither changed quality on these fixtures.
- [ ] Advisor: still never called (0 in 7 runs). Needs a lane Sonnet cannot solve in one
      attempt even with failing cases in hand; otherwise leave it as documentation.
- [ ] `/goal`: a long campaign (6+ lanes, 4+ rounds) where a turn is likely to end early.
- [ ] Run the judge's "sharper Sonnet task first" rule on the escalate fixture with `--runs 3`.
- [x] 0.5.1: in unattended mode the loop ended its turn after round 1's check (2 of 2 blackbox
      runs on 2026-12-12). The main session took `execute`'s step 5 report and "stop" as the
      end of the turn. Now `execute` and `review` say that inside `campaign`'s loop the next
      action is `TOOL next`, with no report and no turn end. The report applies only when the
      skill runs on its own, and the loop says a step skill is one pass. Re-run
      (`--fixture blackbox --runs 2`): 2 of 2 `stop-done`, acceptance 36/36, USD 1.36 and 1.16.
- [ ] `review` step 5 (recap) has no `done` condition: one 0.5.1 run wrote `recap.md` after a
      `continue` verdict, then overwrote it at the end.

## Human attention — `focus-kit` 0.1.0, dev-kit 1.4.0, campaign-kit 0.4.0, docs-kit 1.1.0

**Goal:** the person supervising the kits reads less, decides faster and loses less context
between sessions, without losing their understanding of the code (research and options:
`docs/ai-sdlc/cognitive-load.md`).

- [x] Review map: `## Where to look` and `## Machine-checked` in dev-kit `review.md` and campaign
      `outcome.md`; `## Needs human eyes` in campaign checks; a `Look at:` recap line.
- [x] Decision card (`Decide`, `Recommend`, `If wrong`, `Undo cost`, `On "ok"`) at every gate of
      both kits.
- [x] `focus-kit:Reader-first` output style. Benchmark (Sonnet, 3 prompts, 1 run): 173 mean
      words against 205 for `Concise` and 266 for the default; ends with the next move 3/3 against
      0/3 (`prototypes/focus-kit-trial/RESULTS.md`, USD 0.55).
- [x] `resume.md` at every stop; focus-kit inbox, `SessionStart` hook, status-line segment,
      `dismiss`.
- [x] `max_lines` per slice and `plan_tool.py size`; the checker reports, the reviewer flags.
- [x] `/focus-kit:explain` and a personal vocabulary handed to Claude at session start.
- [x] Pacing line past three open runs; one campaign checkpoint per round.
- [x] `## In plain words` in plans, reviews and briefs; `Reader-first` learning mode on request (`Explanatory` without focus-kit).
- [x] Acronym check in `check_docs.py`; `/focus-kit:inbox page` (static runs page).
- [x] No command needed: `Reader-first` sets `force-for-plugin` (verified headless); a
      `PostToolUse` hook rebuilds the runs page when a run's `resume.md` is written (verified
      headless); finished runs stop asking after 7 days; explain and dismiss trigger on plain
      words.
- [x] Review fixes: inbox shows blocked campaigns despite an outcome, shows dev-kit fixes in
      progress, reads verdict lines in any form, and decides "finished" by pattern; status line
      cached 3 minutes and Write hook guarded in shell; `size` counts untracked files from a
      subdirectory; Reader-first learning mode on request; one `stop-blocks.md` per kit.
      Planned, implemented and approved through dev-kit (`cognitive-load-review-fixes`); its two
      should-fix items followed: `dismiss` clears the status-line cache and rebuilds the page, and
      a failed cache delete no longer stops the Write hook.
      Fixtures: `prototypes/focus-kit-trial/check_focus_tool.py` (14 cases), `check_plan_size.py`.
- [ ] Seeded-bug trial: does `## Where to look` point at a planted bug in 4 of 5 runs
      (`prototypes/ai-sdlc/trial.sh` with a bug in the fixture)?
- [ ] Measure words a human reads per ticket before and after, from trial transcripts.
- [ ] A/B: does a term in the vocabulary stop being glossed under `Reader-first`?
- [ ] Re-run `bench_styles.py --runs 3`; tighten the style if replies stay above ~120 words.
- [ ] Check that the `SessionStart` message shows in the desktop app and VS Code, not only the
      CLI.
- [ ] Run the focus-kit eval suite once and tune the skill descriptions.
- [x] Route coding tasks through dev-kit without the slash command. A repo `CLAUDE.md` rule and a
      wider `plan` description (build, implement, add across areas) did not fire in 3 headless
      probes (Sonnet, 3 turns, 1 run each, USD 0.30); eval cases `implement-multi-area-unplanned`
      and `no-fire-one-file-edit` added. Shipped as hooks: see `## Kit routing` below.

## Kit routing — dev-kit 1.5.0, campaign-kit 0.5.0

**Goal:** one routing decision per coding task, with no slash command:
- direct edit (one area);
- `/dev-kit:plan` (multi-area: starts on its own);
- `/dev-kit:investigate` (bug: starts on its own);
- `/campaign-kit:campaign` (objective over rounds: proposed, never started).

Research, ranked mechanisms and measurements: `prototypes/dev-kit-routing/RESULTS.md`.

- [x] `hooks/route.py`, an identical copy in both kits (`scripts/validate.sh` runs
      `plugins/dev-kit/hooks/test_route.py`, which fails if the copies drift). It works in
      three steps:
  - a `UserPromptSubmit` keyword router records the task's route and adds a one-line note;
  - `PreToolUse` holds Edit and Write until the routed skill has run (plan: until it is
    approved) or the user says "just edit it" / "just fix it" / "no campaign";
  - a direct edit that brings a task's edits to a second area is held the same way, and a
    multi-area hand-off to a non-kit subagent is held once.
- [x] Only typed prompts lift a hold; task notes and other sessions' messages do not. Kit
      agents, `.dev-kit/` and `.campaign-kit/` are never held. A plan lifts holds only while
      its run is live: approved, no `approve` or `blocked` verdict, touched in 7 days.
- [x] Modes `gate` (default), `nudge` (notes only) and `off`, set with `KIT_ROUTING`,
      `DEV_KIT_ROUTING` or `CAMPAIGN_KIT_ROUTING`. Slash-command prompts are never routed, so the
      label workflow is unaffected.
- [x] Measured (Sonnet, one run per route): plan started first with no code written;
      investigate started after one held edit; campaign was proposed in one line with no tool
      calls. Notes alone got investigate 0/5 and campaign 0/5. Replay of 66 real tasks with
      edits: 28/28 multi-area held, 0 missed; 2/38 one-area held (1 real false positive).
      USD 4.14 measured across 32 headless runs.
- [ ] Hold shell writes too (`sed -i`, heredocs into the repo); only Edit and Write are held.
- [ ] A `routing` userConfig row in `/config` (`options` needs Claude Code ≥ 2.1.271).
- [ ] Verify that a subagent's hook input carries the parent's `session_id`; probe the Agent
      hand-off hold live.
- [ ] Probe plan → approve → implement with the hold on and Agent available, `--runs 3` per
      route; re-run both kits' eval suites and check whether `claude plugin eval` runs hooks.

## Factory — factory-kit 0.4.1

**Goal:** a plain dispatcher with its own loop: the ticket's state picks each step, scripts gate
it, a model only builds or judges. Design: `prototypes/software-factory/DESIGN.md`, phases 1 and 3.

- [x] Own loop: ticket store and step machine (todo, build, gate, done), retry on a stronger
      model, judge after two failed gates, one `Factory-Ticket` commit per passing gate.
- [x] Identities (`builder`, `judge`) and routing by role in `config.json`.
- [x] Script gates: owned paths, size, test command.
- [x] Native textkit fixture; no runtime dependency on another kit.
- [x] `dispatch` skill and `scripts/dispatcher.py`: one fresh `claude -p` session per step,
      lock, heartbeat, `state.json`, `notify.log`, `runs.jsonl`, `gates.jsonl`.
- [x] Pacing per backend: waits when a usage window passes its limit; stops a step that waits
      silently after a `rejected` event.
- [x] Survives kill -9 and restart: orphan killed, unclean step quarantined and re-run, no
      duplicate step, no half-written report counted as done.
- [x] Backend seam with a routing `config.json`; `codex` is a stub that fails clearly.
- [x] Tests with a fake `claude` (no spend), run by `scripts/validate.sh`; launchd plist template (replaced by `launchd.py` in 0.4.0).
- [x] Real e2e on the native fixture (`e2e_textkit.py --confirm-spend`, run by hand): two runs on
      2026-12-15, 3 of 3 tickets done in 3 Haiku sessions, USD 0.0055-0.0071 a run; spec 48/48,
      guard 7/7, hidden 30-31/36. Results: `prototypes/software-factory/DESIGN.md`.
- [x] Phase 3 (0.3.0, tested with a fake `claude` only; real run pending): `/factory-kit:charter`
      skill and `init_product.py`; milestone steps plan, scenarios, build, verify, fix with caps;
      planner, scenario-writer and verifier identities; hidden scenarios outside the repo behind
      deny rules; npm lock and `npm ci` pre-step; `e2e_idea.py` (exits 2 without `--confirm-spend`).
- [x] 0.4.0 (tested with a fake `launchctl` only): `track.py` (summary, wait) with a read-only
      `tracker-brief.md`; `launchd.py` (install, uninstall, status, swap at a step boundary);
      `launchd_wrap.py` (signals, exit code, agent removed when done); launchd diagram in the guide.
- [x] 0.4.1: each identity sets an effort per model, always passed as `--effort` and recorded in
      `runs.jsonl`; workers no longer inherit the effort of the session that started the run.

## Factory run panel — factory-kit 0.5.0

**Goal:** see what a factory run has used, and stop it cleanly instead of cutting a worker off
mid-task.

- [x] 0.5.0 (tested with fakes only: fake `claude` and fake `launchctl`, simulated panel windows):
      `dispatcher.py pause` lets the current step and its gate finish, then stops the run as
      `paused`; `launchd.py resume` is the one command to resume or cancel a pause; token counts
      per session in `runs.jsonl`; `track.py report` (text and `--json`); a panel with Pause and
      Resume buttons; the tracker brief allows exactly those two actions, on the user's own words.
- [ ] Check the panel once in the real desktop app (manual check in the plan), and a real
      `launchd.py resume` with the real `launchctl`.

## Factory flow ladder — factory-kit 0.6.0

**Goal:** stop giving up on finished work when the cause is a stale test elsewhere or a change a
little too long.

- [x] 0.6.0 (tested with fakes only): one trim session for a size-only failure; the judge verdict
      `outside` with a repair ticket for one other file and a second gate for the blocked ticket;
      a suite check after each commit with a script-written repair ticket (`--suite`, at most 2
      per test, a repair never causes a repair); the contract rule in the prompts; `--blind-wait-s`
      with 3 waits for a limit with no reset time; the suite in the report, the tracker and the panel.
- [ ] First real run with the suite check and a repair ticket.

## Factory as a company department — factory-kit 1.0.x

**Goal:** Claude Code is the client (spec, hidden checks, verdict); Antigravity with craft-kit is
Engineering, behind `.handoff/`. Replaces the ticket loop of 0.3 to 0.6.

- [x] 1.0.0: the `.handoff/` protocol, `dispatcher.py` as the outer loop, research and
      clarification states, quality ratchets, the macOS lock for `agy` with its canary trial.
- [x] 1.0.1, from the first check with real tools: Claude steps may write their own files (they
      were all refused) and get the exact format of the hidden checks; 3 failures in a row stop
      the run, time limits stop the whole step; git and Antigravity settings are read-only for
      Engineering; its build, tests and app run locked; the guard's test passes on Linux; the
      milestone record is the Client's own (`.factory/record.json`), so Engineering cannot accept
      its own milestone.
- [x] 1.0.2, from the first real run (Bridge): the limit of 12 hidden checks is in the prompt and
      a refused manifest gets one retry; Claude Code tokens and cost are recorded; an Engineering
      line holds its own step's tokens, labelled as partial, and the quota before and after;
      Engineering is told to time-limit every command; a replaced repo or record stops the run;
      `init` refuses a held folder; an accepted milestone's answers are archived.
- [ ] Notice an Engineering session with no activity before the step limit.
- [ ] `.handoff/research.md` and `questions.md` also outlive their milestone, like answers did.
- [x] A run paused for low quota exits 0, so launchd does not start it again. Closed by 1.1.0: the run
      holds inside its own process and goes on by itself.
- [ ] In a project migrated from before 1.0, the report and the panel still list the old milestones
      (`.factory/milestones.json` wins over the new record).
- [ ] First real milestone built by `agy` with craft-kit.

## Vibe as contractor, staffing by fixed rules — factory-kit 1.1.0

**Goal:** spend less of AGY Gemini's week per milestone, and never stop for good on a low allowance.

- [x] 1.1.0 (tested with fakes only): work orders in `.handoff/` with the states `orders-ready` and
      `orders-done`; Vibe runs them in a locked copy, and a script checks, proves and commits;
      off until switched on per product. Reserves for AGY Gemini and Claude Code, holds that end by
      themselves, unreadable capacity holds. Report and panel show the capacities, the reason and
      who did what. The background agent no longer keeps the Mac awake during a hold. No file git
      does not track is written over or deleted, in any spelling. Not covered: a tracked file you
      save in the milliseconds before the write is overwritten, and after a crash a new file of
      yours, not ignored, at the very path and with the very bytes the contractor had is removed.
      The contractor only ever gets what is committed in git, never a file as it is on disk
      (one exception: installed packages, `node_modules` and `.venv`, are copied for the proof, whose
      output it can see), and a
      committed file is written over only when the disk holds exactly those bytes (so not one with
      CRLF, `ident` or filter conversion). Vibe must be signed in with the Mistral plan, not with an
      API key.
- [x] 1.1.0, last backup (tested with fakes only): Claude Code (Sonnet) does a written order when Vibe
      cannot be asked, AGY Gemini is under 35% of its week and Claude Code over 50% and its weekly reserve; same copy, rules,
      proof and commit; `claude_backup: false` switches it off. A child left by Vibe or a proof no longer
      holds the run up. It is ended on exit or pause, except one in its own session that lost its
      parent and left the attempt's folder.
- [x] 1.1.1 (tested with fakes, and once live with Mistral 5 Flash): the contractor can say
      `CANNOT DO: <reason>`, and the order goes back to Engineering after that one attempt, with the
      reason. Its answer to a failed build, test or fix is no longer thrown away. In the live run the
      hopeless second attempt had used 14,467 of 18,141 output tokens.
- [x] 1.1.2 (two real renewals passed on 2026-12-25; a third passed after 3 hours without use): the factory has a Vibe
      sign-in of its own, in a file under `~/.vibe/factory-kit`. Vibe renews its sign-in every 15 minutes or
      so and then saves it; the lock blocked that save in the Keychain, so the sign-in was lost (macOS's log
      shows it at each refusal, and never in a run that worked). The user's `~/.vibe` and Keychain are now
      closed to the contractor. Without a sign-in Vibe is not called. A new one ends the
      stop; a waiting run notices within 30 minutes.
- [x] 1.1.3 (tested with fakes; `agy login --status` read for real signed in, signed out and offline): nothing
      starts while AGY is signed out or offline, and a session that failed for that is done again, not counted.
      Vibe's sign-in is waited for at the start, 10 minutes at most. The run goes on by itself after a sign-in.
- [x] 1.1.4 (tested for real on 2026-12-25: signed out, page, signed in without a click, order done, 37 s): a lost Vibe sign-in opens Mistral's page by itself, 3 a day at most,
      and the work goes on meanwhile. Passwords, codes and approvals stay with the user.
- [ ] 1.1.4 when the browser is not signed in to Mistral: the page should wait for the user (not seen yet).
- [x] Live check of 1.1.2: three real orders passed on 2026-12-25 with a sign-in 25, 26 and 186 minutes old, each
      renewed and saved, no new sign-in. The third ran the same day, at the user's request.
- [x] A sign-in left unused for a night: passed on 2026-12-26, renewed and saved after 10 hours, no page.
- [ ] 1.1.5 (fixed and tested, not installed): a product with a server and a command (`"kind": "http"` with
      `cli`) lost its `cli`, so every hidden check that used the command failed, and a correct delivery was
      rejected. Found on the Harbour trial on 2026-12-26: 6 of 12 checks failed for this reason, one of them
      also for a mistake of its own.
      A Nano model for the contractor now runs on `low` when the staffing file names no effort; Flash stays on `high`.
- [ ] 1.2.0 (the `design` work order is merged; built, tested with fakes only, not installed): a `design` work order. Vibe checks a written design,
      on `max` on Flash, and the whole answer goes to `.handoff/design-review.md`; never to Claude Code. The
      trial's set-up C (a script that starts a separate AGY session for each step) is not part of it.
      Also in 1.2.0 (built, tested with fakes only, not installed): a check reader, off by default, with a
      consent of its own (`staffing.py check-reader on <repo>`), which sends the spec and hidden checks to
      Mistral. Vibe reads a milestone's checks once, and Claude Code corrects or dismisses each doubt.
- [x] 1.2.1 (merged; built and tested with fakes only): a review over 6,000 characters is kept whole, up
      to 60,000, in a file of its own; a `test` order gets 30 minutes instead of 20 unless the staffing file
      names a time; the Client's note in `.factory/note-<mid>.md` is added to every new brief of that milestone.
- [ ] craft-kit 0.5.1 (built, tested with fakes only, not installed): findings go back to the contractor, one
      audit per batch; architecture on Neon unless the work is critical.
- [ ] Live check of the check reader: one real reading, watched, then look for the checks' text in the Vibe
      home and the temporary folder. The consent stays off everywhere until then.
- [ ] One real backup session: that `--safe-mode` and the permission rules hold as described.
- [ ] craft-kit 0.4.0 in `antigravity-skills`, so AGY Gemini writes work orders.
- [ ] craft-kit 0.5.0 (built, tested with fakes only, not installed): the approved staffing rules.
- [ ] One real `design` order through the two kits, with how long it took.
- [ ] Live check with a paid Vibe plan and pay-as-you-go off: editing under the lock, settings
      read-only, export fields and cost.
- [ ] Measure AGY Gemini's week per milestone with orders against 10.6% without.

## Quality guardrails

factory-kit 1.3.0, craft-kit 0.6.0 (in `antigravity-skills`), dev-kit 1.6.0, campaign-kit 0.6.0.
1.3.0 is merged (#29) and not installed.

- [x] Built and tested: one checker (`code_rules.py` and its five modules), copied
      byte for byte into the four kits, with one table of limits. It blocks files over 500 lines,
      functions over 50 (React components and hooks 100, test functions 80), complexity over 10 in
      Python and 15 in JavaScript and TypeScript, more than 7 parameters, 6 copied lines in product
      code (a warning in tests), import cycles, private names of another module, silencers,
      secrets, layers, `.quality.json` changes and unreadable files. Magic numbers, outside URLs,
      environment reads and twice-defined constants only warn. Only new or worsened code counts.
- [x] Wired: factory-kit's verify, Vibe's orders and the Client's exceptions; craft-kit's check;
      `plan_tool.py quality` and `campaign_tool.py quality`; one line or two in each role's prompt.
- [x] Trial on Bridge before anything was wired: 135 blocking findings in its present code, and all
      four accepted milestones would have been stopped. Seven rules had no finding on real code, so
      they are untested there: file length, silencer, secret, layer, policy, unreadable and outside
      URL. Product copied blocks gave one false alarm in two findings: watch the next milestone.
- [ ] Install order (user's decision of 2026-12-27): Bridge m5 accepted, then both kits
      (factory-kit and craft-kit, together, by the user), then a one-time code quality adjustment of
      existing code. Replaced by the user's decision of 2026-12-28: the kits may be installed in
      the middle of m5, with what its code breaks that day excused on record by
      `factory_tool.py allow <repo> --present` (built, tested with fakes only, not installed: "Cut token
      use").
- [ ] A warning may start to block after one accepted milestone with at most 1 false alarm in 10:
      one word in the table (`RULES` in `code_policy.py`, then every copy).

## Vibe takes more from AGY Gemini — factory-kit 1.4.0

**Goal:** spend less of AGY Gemini's week on tests. In Bridge m5 one step cost 4.8 points, 55% of
what it wrote was tests, and four faulty tests cost Vibe sessions and two corrections by hand.
craft-kit 0.7.0 (in `antigravity-skills`) orders the new kind.

- [ ] 1.4.0 (built, tested with fakes only, not installed): a `test-first` order (Vibe writes tests
      from a list of cases, a script keeps them only when they fail as tests of missing code do); the
      proof runs before the work and the new code is broken on purpose after it; a wrong test written
      after the milestone started (`build` and `fix` orders) is corrected in the same Vibe session
      when a script and then Claude Code agree. Not installed; both kits together, by the user
      (since 2026-12-28 also in the middle of m5, "Cut token use").
- [ ] Measure on the first milestone after it, from what is already recorded: AGY points
      (`quota_start` / `quota_end` in `runs.jsonl`); test lines in commits without a `Factory-Order`
      trailer against all lines there (55% today, goal under 20%); commits with `Factory-Repair`; cost
      of the `test-approval` runs; `breaks` of pieces with Vibe's tests against 30 of 50 not noticed
      (60%). Under 2 points saved: drop `test-first` from the offer, one line.
- [ ] With 3 or more repairs that cost a whole attempt in that milestone: look again at a reading of
      each batch by Vibe before it starts.

## Cut token use: AGY Gemini starts fresh for the check — factory-kit 1.5.0

**Goal:** spend less of AGY Gemini's week, the tightest allowance. In Bridge m5 the three steps
after the design used 12.6 points, about 8.5 of them coordinating, in one very long conversation.
Target of the whole work: 4 to 6 points per milestone (an estimate that overlaps with 1.4.0's).

- [x] 1.5.0, first part (built, tested with fakes only, not installed): AGY's jobs are one table
      (`agy_jobs.py`); the check and join of a batch starts a new conversation and writes
      `check-report.md`; `runs.jsonl` names the `job`.
- [x] craft-kit 0.8.0 (in `antigravity-skills`; built, tested with fakes only, not installed): the same
      in AGY's own texts.
- [x] Changing the kit in the middle of a milestone: `allow --present` and a trial on a copy (built,
      tested with fakes only, not installed).
      The user's decision of 2026-12-28 to install before Bridge m5 is accepted rests on it.
- [ ] Watch the first real check: that a new `agy -p` loads craft-kit's skill in `orders-done`
      cannot be tested without `agy`.

## Cut token use: split first, decide about returned pieces — factory-kit 1.6.0

- [x] 1.6.0 (built, tested with fakes only, not installed): a script keeps sensitive work from Vibe; an
      order too large for one try may be split first; a returned piece is retried, split or left to AGY
      on a short Claude Code decision; `reopen-batch` takes up a batch an earlier kit closed.
- [ ] Measure on the next milestone, by the `job` and `coordinator` lines of `runs.jsonl`: AGY points
      after the design against 12.6, the cost of the decisions, pieces that went to AGY anyway. Under 2
      points saved: say so and look again.
- [x] 1.6.0 `limit-settings`: Claude Code's own time limit and `max_decisions`, a `limit-hit` notice for
      a try that stops at our own limit, unknown setting names reported.
- `spec-parts` (dropped, not built): Vibe would have got only the spec parts its order names.

## Lighter tests: factory-kit 1.7.0, craft-kit 0.9.0

**Goal:** spend less on tests without losing the ones that matter. In Bridge m5 a second try started
from nothing: those of orders 22 and 23 cost 10.4 Mtok and 33 minutes, and order 23 had 7 of 8 tests
right.

- [x] factory-kit 1.7.0 (built, tested with fakes only, not installed): the next try of an order gets
      the files of a try that failed only its proof, and repairs them. Any other end starts clean.
- [x] craft-kit 0.9.0 (in `antigravity-skills`; built, tested with fakes only, not installed): AGY
      orders tests by risk. Full lists of cases only for risky work, the main path and the likeliest
      error for the rest.
- [ ] Measure on the next milestone: tokens and minutes of the tries after a failed proof, against
      10.4 Mtok and 33 minutes for two; and the share of breaks not noticed, against 26% in Python and
      55% in web code.
- No script check for tests by risk: on the 24 real test orders none was cheap and reliable. The words
  for sensitive work matched none of them, and the share of requirement ids raised false alarms.

## Screen review and fewer rounds: factory-kit 1.8.0, craft-kit 0.10.0

**Goal:** no product with screens is accepted unseen, and Engineering spends less of its allowance on
rounds of work orders.

- [x] factory-kit 1.8.0 (built, tested with fakes only, not installed): a `react` or `web` milestone
      is accepted only after `Claude Code` has recorded a screen review of that commit and round
      (switch per product, on by default). Work batches are counted per round, and a third is told.
- [x] craft-kit 0.10.0 (in `antigravity-skills`; built, tested with fakes only, not installed): AGY
      plans one batch of work orders per round, two at most.
- [ ] Measure on the next milestone: AGY points and batches per round.

## AGY does less: factory-kit 1.9.0, craft-kit 0.11.0

**Goal:** about 14 AGY points per milestone (milestone 6: 30.5, unfinished).

- [x] factory-kit 1.9.0 (built, tested with fakes only, not installed): four switches per product, off by
      default. `Claude Code` reviews each batch and each round, and builds what `Vibe` failed unless it is
      critical; AGY orders screen tests from `Vibe` and starts anew after the design check. Also
      `stop-after-step` and an optional points limit per milestone.
- [x] craft-kit 0.11.0 (in `antigravity-skills`; built, tested with fakes only, not installed): AGY reads
      the brief for who does what, launches no auditor where `Claude Code` reviews, and reads less code
      (always on).
- [ ] Measure on Bridge milestone 8: AGY points against 30.5 and the goal of 14, sessions and cost of role
      `reviewer`, faults found after a clean review, failed orders `Claude Code` finished, screen tests
      that ran in the proof's lock.

## Fewer stops at the finish: factory-kit 1.10.0

**Goal:** fewer questions, failed tries and repeated reviews than milestone 6 (9 questions, all answered as
recommended; 6 of 8 failed Vibe tries on code rules; one round lost on one code rule; a second full review).

- [x] factory-kit 1.10.0 (built, tested with fakes only, not installed): an `autonomy` switch per product,
      off by default, with `deliver`, a log of questions and a guard on locked tests; a second session in a
      Vibe or `Claude Code` try whose only fault is the code rules; code rules checked before the review, and
      only new commits reviewed after a verdict in the same round; a hand-over page from the kit's records; a
      playbook for the session that runs the Factory.
- [ ] Measure on Bridge milestone 7: questions asked and how often the recommendation was followed
      (`asked --count`), share of Vibe tries unfinished (m6: 35%, goal 20%), tries mended in their second
      session (`rules_found`) and their minutes and tokens, rounds used, AGY Gemini points against 35, faults
      a partial review missed, notes still written by hand.

## The Factory works alone and asks later: factory-kit 1.11.0

The user works like a CEO who is often away: one principle instead of a list of cases (undoable and on this
machine: decide; functionality: default now, question later; critical, hosted or restricted: park it).

- [x] Playbook text: the principle, tested hidden checks, a separate checker after a repeated failure, the return
  page; heal what you can yourself, also after an acceptance and when the kit has no path for it.
- [x] Scripts: with `autonomy` on, the run tests new hidden checks before Engineering starts, and starts a separate
  checker by itself when a check fails twice (Bridge milestone 7: 3 of 4 failing checks were faulty, and AGY spent
  a round on them) (built, tested with fakes only, not installed).
- [x] Scripts: a standing go for an unattended run, for gaps in the spec and locked tests, for a set time
  (built, tested with fakes only, not installed).
- [x] Scripts: `add-fix` adds a fix milestone after an accepted one, with its own hidden checks (Bridge milestone 8:
  six small faults waited for the user twice) (built, tested with fakes only, not installed).
- [x] Skills `verify`, `spec` and `scenarios` say the same as the playbook (built, not installed).
- [x] The session that runs the Factory is on Sonnet, to use less of Claude Code's week: an Opus `factory-advisor`
  agent, a "Models" table in the playbook and a check at the start of a run (built, not installed). Unproven: one
  week of Opus share and reversed decisions decides.
- [ ] Measure on the next Bridge milestone: hidden checks corrected before Engineering, rounds saved by the second
  look, Opus sessions of role `check-tester` and their cost, AGY Gemini points of a fix milestone.

## A repository moved into the product: factory-kit 1.11.1

Found by the 1.11.0 review, older than it: both locks let a repository made in a temp folder be renamed into the
product, and plain `git status` then ran the program its settings name.

- [x] Nested repositories are set aside and the run stops for the user, after every `agy` session and locked
  command; the `verify` skill and playbook use guarded git calls (built, tested with fakes only, not installed).
- [x] Decided 2027-01-01: no lock rule against `git init` or `git clone` (harden and detect).
- [ ] Still exposed: plain git (yours or an editor's) between the moving and the next check, and a process a locked
  run leaves behind that moves a repository in later.

## Waiting: factory-kit 1.12.0

- [ ] Scripts: assumptions, parked pieces and questions as records, and a command that writes the return page.
  Waits because parked pieces need the queue's parked state, and the page is written by hand today without harm.
- [ ] Scripts: a queue over several milestones: park one, go on with the next that does not depend on it. Waits
  because it changes what "current milestone" means in about 8 readers, and dependencies between milestones are
  recorded nowhere. Its last part is covered: the user's answers can become one fix milestone (`add-fix`).

## Factory — still open (0.4.x and later)

- [ ] First real `launchd.py install` and tracker run.
- [ ] Prove the scenario deny rules, and `--restricted`, in the first real `e2e_idea.py` run.
- [ ] Codex backend.
- [ ] Phase 2 (skipped for now): spend gate and report; no deploy runs until it exists.
- [ ] Phase 4: steward and retro, worktrees and merges.

Later (from prior-art research, 2026-12-17). Effort: S under a day, M a few days, L a week or more.

Phase 3 follow-ups (next):

- [ ] S: stall alarm and circuit breaker. Stop after N steps with no merge, kill a step silent for
      N minutes, notify. Check what `--max-failures` and the heartbeat already cover first. Why:
      the factory must notice "stuck" itself ([coco-workflow](https://github.com/skullninja/coco-workflow),
      [OpenAI Symphony](https://openai.com/index/open-source-codex-orchestration-symphony/); users of
      [Gas Town](https://dev.to/mike_lady_d0e50f634af72dd/10-hours-with-gas-town-out-of-a-possible-48-2272)
      found agents stuck for 30 minutes).
- [ ] S: measure the visible-versus-hidden pass gap per milestone, and hash test files before and
      after each builder step. Why: the only way to learn whether hiding scenarios helps
      ([SpecBench](https://arxiv.org/abs/2605.21384), [EvilGenie](https://arxiv.org/html/2511.21654v1)).
- [ ] S: requirement ledger. Numbered charter requirements, each needs a scenario and a ticket,
      only verify marks one passed. Why: stops "declared done early"
      ([Anthropic harness](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)).
- [ ] M: replan once before `needs-user`. After the verify cap, one planner call with the failure
      evidence. Why: fewer interruptions; capped at one extra call per milestone
      ([SWE-AF](https://github.com/Agent-Field/SWE-AF)).
- [ ] M: browser check in verify with a small-output browser CLI and a port block per worker. Why:
      an HTTP 200 says nothing about a React UI
      ([Pulumi on agent-browser](https://www.pulumi.com/blog/self-verifying-ai-agents-vercels-agent-browser-in-the-ralph-wiggum-loop),
      one app, six tests).

Phase 2 (spend gate):

- [ ] M: credential-injecting proxy outside the builder sandbox plus a hard budget stop. Why: real
      keys never enter the builder
      ([Anthropic secure deployment](https://code.claude.com/docs/en/agent-sdk/secure-deployment)).
- [ ] S: the sandbox replaces the deploy, `npx -y` and protected-path spelling checks; they are stopgaps.
- [ ] M: builders under Anthropic's sandbox-runtime with a host allowlist, and a probe of whether
      planted project settings load under `--safe-mode`. Why: closes the "not network-isolated"
      limit; the probe alone is S.
- [ ] S: optional risk tiers in the charter (off by default). Why: sign-off for auth, secrets and
      CI changes, without breaking "only runtime cost needs approval"
      ([Endor Labs, vendor blog](https://www.endorlabs.com/learn/software-factory-examples)).

Phase 4:

- [ ] M: weekly digest with proof per feature (screenshot or recording, cost, first-try pass rate,
      the visible-hidden gap). Why: replaces reading diffs
      ([Amplitude](https://www.amplitude.com/blog/ralph-loop)).
- [ ] S: one cleanup ticket per milestone as the steward's first step. Why: cheapest start of the
      steward ([Osmani](https://addyosmani.com/blog/software-factories/)).
- [ ] M: retro proposes only until evals exist. Why: self-evolving prompts gain little
      ([GRASP](https://arxiv.org/abs/2605.29668),
      [intervention study](https://arxiv.org/abs/2611.29290)).

Claude Projects (research 2026-12-17; not planned soon). A Project on claude.ai/code is no worker
and at best a partial control room. Nothing documented lets a script post into a Project or read
an answer back: `/send-to-project` is typed by the user. Cloud threads use the same Pro allowance,
skip repo hooks and permission rules, and would show the hidden scenarios to every thread
([Claude Projects](https://code.claude.com/docs/en/claude-projects),
[cloud sessions](https://code.claude.com/docs/en/claude-code-on-the-web)).

- [ ] M: answer needs-user questions and spend reports from the phone through
      [Remote Control](https://code.claude.com/docs/en/remote-control). Why: the only documented
      phone path, and scenarios and the spend gate stay on the Mac. Needs a full claude.ai login
      besides the dispatcher's `claude setup-token`, and an interactive session to re-ask in.
- [ ] S: spike a Projects control room: a [routine](https://code.claude.com/docs/en/routines)
      `/fire` trigger plus a private GitHub repo as the message bus. Why: shows whether a Project
      routine accepts `/fire` and reaches the phone. Needs Projects access (Pro waitlist) and web
      setup; with no read-back, the dispatcher must check approvals itself.
- [ ] Watch: at each factory-kit release, re-read the Projects docs for an API to post or read
      messages. Why: it would remove both blockers.
- Not now: cloud threads as overflow builders, only if Mac uptime, not the allowance, becomes the
  limit.

Deliberately not borrowed: a `StopFailure` hook (unless a real run misses a limit), swarm
platforms (cost scales with agent count), human-stepped spec kits.

## Marketplace

- [x] Pinned listings of Anthropic plugins: `skill-creator`, `plugin-dev`, `commit-commands`,
      `security-guidance`, `project-artifact`, `webapp-testing`. `claude-md-management` is
      recommended from `claude-plugins-official` (reserved name).
- [x] On-demand `evals` workflow in CI; `validate.yml` unchanged.
- [ ] Bump the pinned SHAs quarterly and re-check licences.
- [ ] Plugin icons (the only `--strict` validation warning).
