# factory-kit: a product from one idea, running on this Mac

Status: proposal, 2026-12-12; phase 3 built 2026-12-16. factory-kit 0.3.0 adds the charter, milestones and hidden scenarios on top of the 0.2.0 build → gate →
done loop; the 0.3.0 parts passed fake-claude tests only and have no real run yet (see "First real run"). Phases 2 and 4 are not built. Facts are marked **measured** (from this
repo's logs or this machine), **documented** (a source is linked) or **estimate**.

## The shape in one paragraph

You give an idea and answer one short interview. A plain Python script then runs the factory:
it picks the next step, starts one fresh `claude -p` session for it, checks the result with
tests, merges, and repeats. When the Pro allowance runs low it stops starting work, sleeps until
the reset time, and carries on. It interrupts you for one reason only: something that would cost
money at runtime. That arrives as a written report, and work continues on other tickets
meanwhile.

## Where a human is needed

| Moment | What you do | Can it be skipped? |
|---|---|---|
| Start | Answer up to 10 questions once; approve `charter.md` (goal, users, non-goals, kill criteria) | No: a wrong idea built fast is the most expensive failure |
| Anything with a runtime cost | Read `spend/<n>.md`, answer yes or no | No, by your rule |
| Expired login, or the same step failing 3 times | Act on one notification | No |
| Plans, code review, merges, retros | Nothing; a weekly one-page digest is there if you want it | Skipped |

## Spend gate

Ramp tested coding agents with a visible budget: the agents never referred to it in over 14,000
messages, and approved their own extensions 97% of the time when approval was the default. Their
fix was an approver outside the agent ([Ramp Labs](https://labs.ramp.com/research/coding-agents-ignore-spend/)).
So the gate is built from things an agent cannot argue with:

1. **No credentials.** Agent sessions start with a clean environment: no cloud, payment or paid
   API keys. They cannot spend even by mistake.
2. **Blocked commands.** Deny rules and a `PreToolUse` hook stop deploy and provisioning commands
   (`cdk deploy`, `terraform apply`, `gcloud`, `vercel`, `fly`, `stripe`) and write a request.
3. **Limited network.** The sandbox allows package registries and documentation only.
4. **Stand-ins.** Every paid service is built against a local fake first, so the product keeps
   moving while a request waits. StrongDM does the same with clones of Okta, Jira and Slack
   ([StrongDM](https://factory.strongdm.ai/)).
5. **The script spends, not the agent.** After your yes, the dispatcher runs that one approved
   deploy step with that one credential.

Each report `spend/<n>.md` has the same fields:

| Field | Content |
|---|---|
| What and why | the service, and the feature that fails without it |
| Cost per use | price per call or per user action, with the pricing page linked |
| Fixed monthly cost | what it costs at zero traffic |
| Worst case per month | at the proposed hard cap, and where that cap is set |
| Free alternative | the best one, and what it gives up |
| Until you answer | the stand-in used, and which tickets are parked |
| Undo | how to turn it off, and what data would be lost |

A free tier needs a report too, because free tiers end.

## The loop

| Step | Who | Model | Output |
|---|---|---|---|
| Charter | one interview with you | Opus | `charter.md` |
| Milestone: product spec and architecture | planner | Opus, once per milestone | `spec.md`, `architecture.md`, `tickets.json` |
| Hidden scenarios | a separate session that never sees the code | Sonnet | `scenarios/`, stored outside the repo |
| Build one ticket | builder in its own git worktree | Haiku; Sonnet after one failed gate | a branch |
| Gate: tests, lint, owned paths, size | **the script**, no model | none | pass or fail |
| Scenarios against the running app | verifier | Sonnet | `verdict.json` |
| Merge to local `main` | **the script** | none | a commit |
| Suite: every test of the repo, after each commit (0.6.0) | **the script**, no model | none | green, or a repair ticket written by the script |
| Judge | only after two failures | Opus | a sharper ticket, a split, a drop, or `outside`: one other file to repair first |
| Steward: duplication, file size, drift from `architecture.md` | every 10 merges | Sonnet | refactor tickets |
| Retro | once per milestone | Sonnet | proposed prompt changes |

- **Why Haiku builds.** In the trial, Haiku builders matched Sonnet's scores at 2-3 cents a run
  (**measured**, small fixture, two runs). The same runs spent 60-63% of their cost on the Opus
  judge, so calling the judge only after two failures saves far more than cheaper builders do.
- **Why a script orchestrates.** In two of four trial runs the orchestrating model ended its turn
  halfway and the work just stopped (**measured**). A script cannot decide it is finished.
- **Auto-improvement.** A retro change is applied without you only if the kit's evals pass with no
  regression. The retro can never edit the gates, the spend rules, the scenarios or the evals.
- **Why hidden scenarios.** Anthropic's harness post and Factory's Missions both separate the
  builder from the checker. StrongDM keeps scenarios outside the codebase because agents learn to
  pass the tests they can see. This repo's trial shows that measurable criteria matter: an
  acceptance suite took quality from 31-33/36 to 36/36 (**measured**). It did not test hiding them.
- **Why the steward.** The strongest case against lights-off factories is slow decay: HumanLayer
  reports agent-built codebases starting to struggle after three to six months, and a two-week
  rewrite ([Why Software Factories Fail](https://github.com/humanlayer/advanced-context-engineering-for-coding-agents/blob/main/wsff.md)).
  A steward reduces that risk. Nobody has shown that it removes it.

## Identities and backends

Decided by the user on 2026-12-13: Claude Code stays the top-level identity, and worker identities
can run on Claude Code or Codex.

- **Orchestrator: Claude Code.** It owns the charter, chooses who takes each piece of work, and
  decides after failures. A script gives it a heartbeat: one fresh session per decision, plus the
  lock, the pacing and the spend gate. In the trial an orchestrating model ended its turn halfway
  in 2 of 4 runs (**measured**), so the loop itself stays in code.
- **Worker identities:** PM, architect, developer, reviewer, verifier, steward. Each is one file:
  role prompt, tools, owned paths, and a model for each backend.
- **Routing table:** role → backend and model. It changes on evidence, such as trial scores and
  allowance used per role, never on a model's own say.
- **A ladder instead of a review (factory-kit 0.7.0).** A change is not reviewed when it passes: the
  0.7.0 plan found reviews of passing work harmful (stated there; not measured in this file). A ticket that fails its gate climbs
  instead: build, a stronger retry, a first judge on another worker model (advice only, it never
  drops a ticket), one more build, the Opus senior judge, one more build, then the user. With no
  other model the first judge is skipped. The different model sits where a failure already proves
  the first author is stuck.
- **One allowance per pool.** A pool is one account on one tool (`claude-plan`, `chatgpt-plan`,
  `vibe-plan`), paced and shown on its own. Each role lists its pools in order; a pool that is
  out of allowance, signed out or not proven safe is skipped, and a step goes to Claude only when
  `claude-plan` is in the role's list. Planner, scenario writer and senior judge stay on Claude.
  The tools run on flat plans, so the cost is allowance, not money per use. Each worker runs in a
  lock that blocks the hidden tests, other projects and browser data, and a pool is used only after
  a real trial session (the canary) has shown the lock holds.
- **Price tiers, for orientation only** (API list prices, **documented**): GPT-6.3 Astra $8/$40 per
  million tokens in and out, against Opus 5.5 at $4/$20; GPT-6.2 Sol $2/$10, the same as Sonnet 5.5;
  GPT-6 Luna $0.10/$0.50, the same as Haiku 5.5
  ([OpenAI pricing](https://developers.openai.com/api/docs/pricing)). On subscriptions the cost is
  allowance, so what matters is quality per share of the allowance, which nobody has measured for
  these roles.

Claude Max or ChatGPT Pro, both $100 a month:

| | Claude Max | ChatGPT Pro ($100 tier) |
|---|---|---|
| Usage | 5x Pro, every 5 hours and every week | about 5x Plus when launched in April 2026; the current figure is not on the pricing page |
| 5-hour limit | yes | none |
| Shared with | Claude chat and Cowork | ChatGPT Work |
| Extras | $100 a month in API credits | larger cloud machines, Ultrafast on eligible tiers |

Sources: [claude.com/pricing](https://claude.com/pricing),
[Codex pricing](https://developers.openai.com/codex/pricing), read 2026-12-13.

**Decision rule:** start with Claude Pro and ChatGPT Plus ($40 a month). Run the same fixture with
each role on each backend, record quality and allowance used, and upgrade whichever pool runs out
first.

## Its own kit

Decided by the user on 2026-12-13: factory-kit is its own kit, with its own logic. It depends on
no other kit at runtime.

- **Not a campaign, not a dev-kit run.**
  - campaign-kit is ReAct: a model chooses each next action from what it has observed.
  - dev-kit is plan-and-execute: one plan, approved up front, then carried out in waves.
  - The factory is an assembly line. Code picks the next step from each ticket's state. A model
    is called only for work that needs judgement, with one role and one ticket per session.
    Everything that can be checked is a script: tests, owned paths, size, merge. Escalation is a
    rule (two failed gates → judge), never a model's choice.
- **Why its own code.**
  - Fewer tokens: a step loads one short role file and one ticket, not a kit's skill text, its
    sub-agents and its ledger. Gates cost no tokens.
  - No coupling: a change in another kit cannot break the factory.
- **Borrowed as ideas, written as its own code:** paths owned per worker, a checker separate
  from the builder, a failed step's files set aside.
- **dev-kit stays the way this repository builds factory-kit** (`CLAUDE.md`). That is not part
  of the factory. Step sessions run with `KIT_ROUTING=off`, so no step is pulled into a kit.
- **Phase 1 leftovers to replace:** `driver_campaign.py` (imported at `dispatcher.py:32`), its
  fixture from `prototypes/campaign-kit-trial/trial.py`, and the e2e script built on them.

## Running continuously and resuming

- **Reading the allowance (measured).** `claude -p --output-format stream-json` emits
  `rate_limit_event` with the 5-hour and weekly utilisation and `resetsAt`. The dispatcher starts
  no step above 85% of the 5-hour window, or above a weekly share you set (70% leaves you 30%).
  Then it sleeps until `resetsAt`.
- **Hitting the limit mid-step.** Claude Code can wait by itself with
  `CLAUDE_CODE_RETRY_WATCHDOG=1` ([documented](https://code.claude.com/docs/en/errors)). An open
  report says headless runs wait silently, so a second copy was started and about half a weekly
  limit was lost ([issue 108211](https://github.com/anthropics/claude-code/issues/108211)). So:
  one lock file, one dispatcher, and a short `CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS`
  so that a step fails fast and the dispatcher does the waiting. To verify in phase 1.
- **Every step is restartable.** State is files plus git. A step that dies is run again from its
  ticket in a fresh worktree.
- **Login.** The ordinary CLI login expired on this machine and stopped tonight's trial
  (**measured**). The factory needs the long-lived token from `claude setup-token`, kept in the
  macOS Keychain.
- **Sleep.** This Mac sleeps after 1 idle minute, also on mains power (**measured**, `pmset`). A
  `launchd` job restarts the dispatcher, and `caffeinate -is` keeps the Mac awake on mains power.
  Closing the lid still stops the work.

## What each plan buys

Prices and multipliers: [claude.com/pricing](https://claude.com/pricing), read 2026-12-12.

| | Pro | Max | Ultra |
|---|---|---|---|
| Price per month | $20 | $100 | $200 |
| 5-hour limit | 1x | 5x | none, for verified accounts |
| Weekly limit | 1x | 5x | 10x |
| Monthly API credits | none | $100 | $200 |
| Fable models | paid extra | up to half the weekly limit | up to half the weekly limit |
| One lane at full speed (**estimate**) | 14 h a week | 68 h a week | 136 of 168 h |
| Small tickets a week, using 70% (**estimate**) | about 175 | about 890 | about 1,770 |

How the estimates were made:
- 14 trial runs on 2026-11-06 cost $13.82 at API prices and used 56 points of the 5-hour limit:
  about $25 per window (**measured**). The two Haiku campaigns on 2026-12-12, on Pro, used 7
  points for $1.85: about $26 per window (**measured**).
- The weekly figure moved 9 points while the 5-hour figure moved 70, so a week holds about 7.8
  windows, or about $190 at API prices. Both figures are rounded, so read it as $170-215.
- One lane burns about $14 an hour in those trials. A small ticket cost $0.66-0.84. Medium and
  large tickets have not been measured.
- The plan on 2026-11-06 is assumed to be Pro; the matching cost per point supports that. Max and
  Ultra are the published multipliers applied to these figures.

What this means:
- On Pro the **weekly** limit decides, not the 5-hour one. "Continuous" means about two hours of
  full-speed work a day, spread out by the dispatcher.
- Usage per dollar is the same on all three. Max and Ultra add API credits, which can pay for the
  product's own Claude calls, or for `claude -p` with a key from the linked Console organisation
  ([support article](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)).
- For scale, Anthropic's three-agent harness built a retro game maker for $200 in 6 hours, and a
  later version built a music app for $124.70 in about 4 hours
  ([Anthropic](https://www.anthropic.com/engineering/harness-design-long-running-apps)). The
  second is about two thirds of a Pro week.
- **Start on Pro.** Move to Max when the weekly limit has starved a healthy queue two weeks
  running.

## Existing options compared

GitHub figures read 2026-12-12.

| Option | What it is | Fits your goal? |
|---|---|---|
| [clodfarm](https://github.com/matank001/clodfarm) | Docker farm of Claude Code agents, paced on real 5-hour and weekly usage, leaves 20%; MIT, 198 stars on 2026-12-17 (227 recorded 2026-12-12; the page gives no history), last push 2026-10-23 | Closest on pacing. No spend reports or hidden scenarios seen in its README |
| [Fresnel](https://github.com/felipearos/fresnel) | Claude Code crew that works a GitHub backlog and merges; claimed nearly 1,300 merged tickets in 3 codebases (unverifiable now: the page returned 404 on 2026-12-17); MIT, 0 stars | Closest on autonomy. Needs Linux, and a person decides what to build |
| [Gas City](https://github.com/gastownhall/gascity) | toolkit for building your own agent factory; MIT, 1,654 stars | Built for many parallel agents: too heavy for Pro |
| [paperclip](https://github.com/paperclipai/paperclip) | org charts, budgets and approval gates for agents; MIT, 121,329 stars | Good governance ideas; a large platform to adopt |
| [Ralph](https://github.com/frankbria/ralph-claude-code) | one agent in a loop until tests pass; MIT, 9,751 stars | Simple and proven for one task; no product planning |
| [Attractor](https://github.com/strongdm/attractor) | StrongDM's written spec for a factory agent; Apache-2.0, last push 2026-03-17 | A specification to borrow from |
| [Factory Missions](https://docs.factory.com/missions/overview) | commercial: orchestrator, workers, validators; its docs page is marked deprecated | Same roles as here; a separate paid product |
| `/goal`, Ultracode, scheduled tasks | built into Claude Code | `/goal` inside a step; Ultracode is too costly; scheduled tasks are a fallback timer |

**Recommendation: build a thin `factory-kit` that stands on its own,** with no other kit at
runtime (see "Its own kit"). The new code is the dispatcher, the
pacing, the spend gate and the scenarios. Borrow clodfarm's pacing and Fresnel's
one-ticket-one-claim rule.
None of these projects was installed or run for this comparison.

## Build order

| Phase | Deliverable | Done when |
|---|---|---|
| 0, done | Haiku versus Sonnet builder trial | results: `prototypes/campaign-kit-trial/RESULTS.md`, batch 5 |
| 1 | Dispatcher: lock, pacing, sleep and resume, on the textkit fixture | it survives a forced limit, a kill and a reboot with no duplicate run |
| 2, skipped 2026-12-16 | Spend gate and report | a ticket that needs a paid API yields a report, spends nothing, and other tickets continue |
| 3, built in 0.3.0; real run pending | Charter, milestones, hidden scenarios | a one-line idea becomes a working local app with no other input |
| 3.x, follow-ups | Stall alarm, visible-versus-hidden gap, requirement ledger, one replan, browser check | listed with effort in `ROADMAP.md`, "Later (from prior-art research, 2026-12-17)" |
| 4 | Steward, retro, weekly digest | one retro change is applied because its evals passed |

It touches several areas of the repo, so it goes through `/dev-kit:plan`.

**Product stack (user decision, 2026-12-16):** Python stdlib, Node, React, HTML/CSS and popular
npm UI libraries (MUI, Tailwind and others). AWS only through CDK in TypeScript. No deploy
(`cdk deploy`, `cdk bootstrap`, any AWS hosting) runs until the phase 2 spend gate exists, and then
each one needs human approval.

**Known limits of phase 3 (not proven):** hidden scenarios are held by permission rules that no
real run has tested; builders are not network-isolated; run the dispatcher without AWS or other
cloud credentials in its environment.

## First real run, 2026-12-15

factory-kit 0.2.0, `e2e_textkit.py --confirm-spend`, run twice on its own textkit fixture
(3 tickets). Claude Code 2.1.319, Pro plan. All figures **measured**.

| | Run 1 | Run 2 | campaign-kit, same task (`RESULTS.md`) |
|---|---|---|---|
| Cost per run, USD | 0.0071 | 0.0055 | 0.92-1.11 (batches 3 and 5) |
| Sessions | 3 Haiku builders; no retry, no judge | the same | orchestrator, runners, checker, Opus judge |
| Spec, guard | 48/48, 7/7 | 48/48, 7/7 | |
| Hidden suite (36 cases) | 30/36 | 31/36 | 31-33/36 with only the spec visible; 36/36 when runners could run the acceptance suite |

- **Each ticket took one session:** 5-7 turns, 7-13 s, USD 0.0015-0.0031. Each session read
  17-27k tokens from cache and 3-8k new ones.
- **The slim session works with a real model.** The role file replaced the default system
  prompt, tools were limited and permissions set to `dontAsk`. No step failed on a permission.
- **Both runs missed the same 5 hidden cases.** Haiku followed the spec's examples, not its rule:
  - slugify spelled out only the listed letters (Æ, Ø, ß), so Ł, Œ, Þ and Đ were dropped;
  - escape_cell quoted the number forms "-1.5e3" and "-.5" as if they were formulas.
  Run 1 also had one error in `durations`. Hidden scenarios (phase 3) are meant to catch this
  class of miss. Whether a Sonnet builder avoids it is untested.
- **Allowance:** too small to isolate. After both runs the 5-hour window read 19% and the
  weekly one 2%.
- **Not exercised with a real model:** a failed gate, the retry on a stronger model, the judge,
  a real usage-limit pause, a reboot.

## Not verified

- Whether Haiku builds well on UI work, larger codebases or vaguer tickets than the fixture's.
- Whether a headless run without the watchdog setting also waits at the limit.
- Cost of medium and large tickets.
- Whether the sandbox's network limits hold for every tool a build needs.
