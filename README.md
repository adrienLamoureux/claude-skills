# claude-skills

My Claude Code skills, packaged as a plugin marketplace named **`adrien-skills`**.

```
claude-skills/
├─ .claude-plugin/marketplace.json   the catalogue: my plugins + pinned picks from Anthropic
├─ plugins/
│  ├─ dev-kit/       developer family: plan → implement → review, investigate, pick-model
│  ├─ campaign-kit/  campaign family: interview → execute lanes → review and iterate (ReAct)
│  ├─ factory-kit/   autonomous Factory Client plane (charter, spec, hidden scenarios, .handoff/ loop, run panel)
│  ├─ docs-kit/      skills/archon-document   twin HTML + MD engineering docs
│  ├─ focus-kit/     attention: reader-first style, inbox, explain, runs page
│  └─ career-kit/    skills/tailor-resume     truthful job-tailored résumés (resume-forge)
├─ template/my-skill/SKILL.md        start a new skill from here
├─ vendor/                           skills from others (see vendor/README.md)
├─ scripts/validate.sh               `claude plugin validate` on everything
└─ ROADMAP.md                        planned work
```

A plugin is the unit you install; a skill is what you invoke. Plugin skills carry the plugin
name as a prefix: `/dev-kit:plan`, `/campaign-kit:campaign`, `/docs-kit:archon-document`.

## The two workflow families

Both keep the main session as a thin orchestrator and push reading and writing to sub-agents
on cheaper settings. Execution and checking run on **Sonnet**; planning, review and judging run
on **Opus**. Every agent writes its detail to a file and replies in a few lines, so the main
session's context stays small.

| | Developer — `dev-kit` | Campaign — `campaign-kit` |
|---|---|---|
| Pattern | plan-and-execute | ReAct (reason → act → observe, in rounds) |
| Use for | one well-defined ticket | an open-ended objective measured over many steps |
| Steps | `plan` → `implement` → `review` (+ `investigate` for bugs) | `interview` → `execute` lanes → `review` and iterate (`campaign` runs the loop) |
| Human gates | approve the plan; act on the review | approve the brief; pivots and blockers (configurable) |
| Run folder | `.dev-kit/<slug>/` (or any `DIR=`, inside or outside the repo) | `.campaign-kit/<slug>/` |
| Ends with | `review.md` (the verdict) and `recap.md`, a résumé of at most 8 lines | `outcome.md` (the final report) and `recap.md`, a résumé of at most 8 lines |
| Branch | `implement` creates `dev-kit/<slug>` when on the default branch; never pushes | runners never switch branches unless the brief allows it |

### Model and effort routing

| Role | Agent | Model | Effort |
|---|---|---|---|
| map the repo | `dev-scout` | sonnet | medium (high for L) |
| plan | `dev-planner` | opus | S medium · M high · L xhigh |
| implement a slice | `dev-implementer` | sonnet | medium or high, set per slice by the planner |
| run gates, ownership, contract drift | `dev-checker` | sonnet | medium |
| review and judge | `dev-reviewer` | opus | S medium · M high · L or sensitive xhigh |
| investigate a bug | `dev-investigator` | sonnet | high (escalates to opus medium) |
| design the campaign | `campaign-strategist` | opus | medium / high / xhigh by scope |
| act on a lane | `campaign-runner` | sonnet (opus once after a failure) | medium or high, set per action by the judge |
| measure and verify | `campaign-checker` | sonnet | medium |
| judge a round | `campaign-judge` | opus | medium routine · high on failure · xhigh final or last round |

Defaults live in each agent's `model:` / `effort:` frontmatter; skills raise or lower effort
per call. To override, copy an agent file into `~/.claude/agents/` with the same `name:`.
`/dev-kit:pick-model` gives the same routing advice for any other workflow.

### With `/goal` and `/advisor`

Claude Code features the kits work with but cannot switch on: only you can set a goal or an
advisor.

- **`/goal <condition>`** keeps the session taking turns until a small fast model judges the
  condition met from the transcript. Use it to run a kit unattended:
  - dev-kit, after you approve a plan: `/goal Run /dev-kit:implement <slug>, then
    /dev-kit:review <slug>; on changes-required run /dev-kit:implement <slug> fix and review
    again. Done when a review shows verdict approve or blocked, after two fix cycles, or when
    dev-kit stops on a blocker or a question for me.`
  - campaign-kit, for an `unattended` campaign: `/goal Run /campaign-kit:campaign <slug> until a
    "campaign <slug>:" status line says done, waiting for you, or blocked.` Every step prints
    that line, from `campaign_tool.py next`.

  For one checkable condition a single session can reach (a test suite passes, a changelog is
  complete), `/goal` alone is cheaper than a campaign: no strategist, checker or judge.

  In the campaign trial (`prototypes/campaign-kit-trial/RESULTS.md`) a working campaign
  finished in one turn with or without a goal, and the goal ended on the `done` status line
  after one check (USD 0.003). It mattered only when the kit was blocked. There it pushed past
  an early stop, but also pressed the orchestrator into measuring the criteria itself, which
  the skills now forbid. Treat it as insurance for long unattended runs, not as a quality gain.
- **`/advisor opus`** lets the working model consult Opus, and every sub-agent inherits it.
  The kits use it only at failure points: a Sonnet worker asks once before a second attempt,
  and the investigator once before settling a low-confidence ranking (then `investigate`
  offers its Opus relaunch instead of running it). It also reaches the Opus agents, so every
  agent prompt caps it at one call. One call re-reads the whole transcript at Opus rates,
  uncached: about USD 0.14 on a near-empty session. In seven advisor-enabled campaign runs it
  was never called, because no runner needed a second attempt, so its quality effect is
  unmeasured. It is experimental, needs the Anthropic API, and is off unless you turn it on.
  campaign-kit has its own, bounded escalation instead: the judge can put a failing lane's next
  action on Opus once (see `plugins/campaign-kit/README.md`).

### Token use

- Skill and agent descriptions load in every session, so they say when to use the skill and
  little else; the detail lives in the skill body, loaded only when it runs.
- Orchestrating skills set `effort: medium` for their own turn (they dispatch and relay; the
  agents do the thinking). On the 5.5 models a change of effort keeps the prompt cache. No
  skill sets `model:`: a per-turn model switch re-reads the whole conversation uncached.
- The checkers and the scout set `omitClaudeMd: true`: they take everything from their brief,
  and the scout reads `CLAUDE.md` as a file anyway.
- Agents write detail to files and reply in at most 80-150 words; the campaign checker carries
  its manifest format inline instead of reading `formats.md` every round.

## Code rules

One checker, identical in `factory-kit`, `craft-kit`, `dev-kit` and `campaign-kit`, judges new and
changed Python, JavaScript and TypeScript. Old code over a limit may stay, not grow.

| Measure | Blocks above |
|---|---|
| lines in a file | 500 |
| lines in a function | 50; React component or hook 100; test function 80 |
| complexity | 10 in Python, 15 in TypeScript and JavaScript |
| parameters | 7 |
| copied lines | 6 (blocks in product code, warns in tests) |

It also blocks import cycles, private names of another module, silencers, secrets, broken declared
layers, a changed `.quality.json` and unreadable files; it only warns on magic numbers, outside
URLs, environment reads outside the config module and a constant defined twice. It makes code
cheaper to change, not less buggy. Details: the kit READMEs; status: `ROADMAP.md`.

## The human side — `focus-kit`

Agents scale; the person who reads, decides and checks does not. Both families are built to
spend that attention well (research and options: `docs/ai-sdlc/cognitive-load.md`):

- **Point, don't dump.** `review.md` and campaign `outcome.md` open with `## In plain words`
  and `## Where to look` (at most three places that need a person, each with its question) and
  list what was `## Machine-checked`, so the reader can skip it. The recap carries a `Look at:`
  line.
- **Decide on a card.** Every stop that needs you ends with five lines: `Decide`, `Recommend`,
  `If wrong`, `Undo cost`, `On "ok"`.
- **Small batches.** Each dev-kit slice has a `max_lines` budget; `plan_tool.py size` flags a
  slice over 1.5 x its budget for the reviewer.
- **Resume, don't rebuild.** Every stop writes `resume.md` (where, did, needs).

`focus-kit` adds what works across runs and sessions, with no command to type: the
`Reader-first` output style (on once installed), an inbox of the runs waiting on you (shown at
session start), explanations and a personal vocabulary when you ask in your own words, pacing
past three open runs, and a page of every run's state that hooks keep current. See
`plugins/focus-kit/README.md`.

## How the kits fit together

There are **7 active custom kits** across two repositories (`claude-skills` and `antigravity-skills`):

- **Tier 1 — One ticket:** `dev-kit` (`Claude Code`, human-in-the-loop plan → implement → review).
- **Tier 2 — One open-ended goal:** `campaign-kit` (`Claude Code`, ReAct rounds until measurable criteria pass).
- **Tier 3 — Autonomous product Factory:** `factory-kit` 1.11.0 (`Claude Code` Client/PM/QA/Judge + outer loop) paired with `antigravity-skills/plugins/craft-kit` (`AGY-Gemini` Orchestrator as sole Engineering Lead + `AGY-Claude` Staff Reviewer), with `Vibe` as an optional contractor that can also write the tests before the code (its work orders need craft-kit 0.4.0, design orders 0.5.0 and `test-first` orders 0.7.0, none released yet). Before switching it on: keep pay-as-you-go off at Mistral and sign Vibe in with your Mistral plan, not with an API key; a product's code goes there only once switched on for it (`plugins/factory-kit/README.md`).
- **Utility kits (all in `claude-skills`):** `focus-kit` (attention & inbox), `docs-kit` (twin HTML + MD docs), `career-kit` (résumés).

```mermaid
flowchart TB
    Human["Human (approves docs/charter.md, monitors focus-kit inbox & Run Panel)"]

    subgraph CS["claude-skills — factory-kit 1.11.0 (Claude Code, Claude Pro)"]
        PM["factory-pm (Opus): writes behavioral docs/spec.md (R1..Rn)"]
        QA["factory-qa (Sonnet): writes hidden checks in repo.scenarios/"]
        Loop["dispatcher.py + launchd + Run Panel (autonomous outer loop)"]
        Verify["factory_tool.py verify / accept / reject (tamper, ratchets, suite, QA)"]
    end

    subgraph Contract["Black-Box Contract (inside product repo)"]
        Handoff[".handoff/ (milestone.json, brief.md, app.json, delivery.md, verdict.md)"]
        Protected[".factory/ (runtime state, pause, lock — protected from Engineering)"]
    end

    subgraph AGY["antigravity-skills — craft-kit (Google AI Pro)"]
        Orch["AGY-Gemini Orchestrator (sole Engineering Lead / CTO)"]
        Arch["AGY-Gemini Carbon High (/architect — docs/architecture.md + ADRs)"]
        Rev["AGY-Claude Partner (second design check, 3-milestone health check)"]
        Craft["AGY-Gemini Neon High + Helium Medium Crafters (branch factory/mid)"]
    end

    Human -->|"1. approve charter"| PM
    Loop -->|"only on needs-user / done"| Human
    PM --> QA --> Handoff
    Loop -->|"single opaque agy call"| Orch
    Handoff --> Orch
    Handoff -->|"design check and work orders, run by the script"| Vibe["Vibe (optional contractor, locked copy)"]
    Orch -->|"self-triages"| Arch
    Arch -->|"critical work"| Rev
    Orch --> Craft
    Craft -->|"craft_check.py --mark-delivered"| Handoff
    Handoff --> Verify
    Verify -->|"ACCEPTED -> next milestone"| Loop
    Verify -->|"REJECTED (observable verdict.md)"| Handoff
```

## Use it

```bash
claude plugin marketplace add adrienLamoureux/claude-skills   # from GitHub
claude plugin marketplace add ./claude-skills                 # or a local checkout, for editing
claude plugin install dev-kit@adrien-skills
claude plugin install campaign-kit@adrien-skills
claude plugin install factory-kit@adrien-skills
claude plugin install focus-kit@adrien-skills
```

With a local checkout added, edits load at the next session or after `/reload-plugins`.
When a skill moves here from `~/.claude/skills/`, delete the old copy so only one version loads.

## Recommended from Anthropic

Listed in the catalogue from upstream, pinned to a commit, never copied (see
`vendor/README.md`). Install them like my own: `claude plugin install <name>@adrien-skills`.

| Plugin | Why it is here |
|---|---|
| `skill-creator` | write, eval and tune the skills in this repo |
| `plugin-dev` | agents, hooks, commands and manifests for these plugins |
| `commit-commands` | `/commit` and `/commit-push-pr`: the step after a dev-kit review approves |
| `webapp-testing` | Playwright checks for front-end acceptance criteria |
| `project-artifact` | a shareable status page for a campaign |
| `security-guidance` | opt-in: security warnings on edits and a per-turn LLM diff review (costs tokens every turn) |

Also recommended, but a third-party catalogue may not list a `claude-*` name, so install it from
Anthropic's own marketplace (built in to Claude Code):

```bash
claude plugin install claude-md-management@claude-plugins-official   # keeps CLAUDE.md, where dev-kit reads gates, current
```

## Add a skill

1. Copy `template/my-skill/` into a plugin's `skills/` folder (or make a new plugin with its own
   `.claude-plugin/plugin.json` and add it to `marketplace.json`; keep both names identical).
2. Write the `description` carefully: it is the only text Claude reads to decide when to load it,
   and it loads in every session, so keep it to when to use the skill.
3. Draft and test it with the `skill-creator` skill; add cases under the plugin's `evals/`.
4. Run `scripts/validate.sh`, bump the plugin `version`, commit.

Sub-agents go in the plugin's `agents/` folder with `model:` and `effort:` set to the cheapest
pair that does the job; skills launch them as `<plugin>:<agent>`.

## Evals

`dev-kit` and `campaign-kit` ship `claude plugin eval` suites (trigger and outcome checks,
each case run with and without the plugin). They cost real tokens, so CI runs them only on
demand: the `evals` workflow, or locally:

```bash
claude plugin eval plugins/dev-kit --max-cost-usd 5 --no-publish
```

## Where a skill belongs

- Used across projects → here.
- Only meaningful inside one repository (a deploy check, a repo-specific workflow) → that
  repository's committed `.claude/skills/`.

## Rules

- No employer names, client data, credentials or personal contact details in any skill.
- Skills from others: install first, list second, copy last (see `vendor/README.md`), licence
  checked.

## Licence

MIT, see `LICENSE`. Vendored and listed skills keep their own licence (see `vendor/README.md`).
