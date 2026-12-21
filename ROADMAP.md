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

## Factory worker pools — factory-kit 0.7.0

**Goal:** build on a flat-plan coding tool (Codex or Vibe) instead of the owner's Claude allowance,
with the tool locked out of the hidden tests, other projects and browser data until a real trial
proves the lock.

- [x] 0.7.0 (tested with fakes, and with the real sandboxes but no model session): pools in
      `config.json` (`pools`, an ordered list per role, no `pools` key = 0.6.0); the Codex and Vibe
      backends; `doctor.py check` (free) and `doctor.py canary` (one real session, run by the user,
      recorded per binary version, repo and lock settings); other projects, browser data and the
      private folders blocked by default, `allow` opens one folder for reading; a ticket's worker in
      `tickets.json`, `runs.jsonl`, the report, the tracker and a `Factory-Worker` trailer; a pool
      that is out of allowance, signed out or not proven is skipped, and a step falls back to
      Claude only when `claude-plan` is in its role's list; a first judge on another worker model
      (advice only) before the Opus senior judge; building goes on while at most 2 tickets wait for
      the senior judge, never past a repair; new alert `pool-off`; the `Codex backend` line is closed.
- [x] 0.7.0 review fixes, probe side: the canary also asks to move the repo, the pool's `home` and its
      root (`anchors` / `moved`), `~/.gemini` is private, the factory reads and writes the files a
      worker can touch without following links or blocking on pipes, and `doctor.py` prints why a
      lock could not start. `agy` as a worker is for 0.8.0.
- [x] The fake `launchctl` writes its state in one step and one launchd test waits for that write
      (the red check on `main` was a race in the test, not in `launchd.py`).
- [ ] Before any real run: 0.6.1, agent settings (`CLAUDE.md`, `.claude/`) edited while a run is
      stopped partway must never be lost: set them aside and say where.
- [ ] First real canary on the Codex pool (a real session under the lock, with the real `codex`).
- [ ] First real canary on the Vibe pool (a real session under the lock, with the real `vibe`).
- [ ] First real run on each pool: the tools' real limit and sign-in messages are not known yet
      (matched loosely, raw text kept in `pool-errors.jsonl`), and a denied `.factory` folder may make
      a test tool complain: watch the first real ticket.
- [ ] Later trial: a worker writes one milestone's tickets.

## Factory — still open (0.4.x and later)

- [ ] First real `launchd.py install` and tracker run.
- [ ] Prove the scenario deny rules, and `--restricted`, in the first real `e2e_idea.py` run.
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
