---
name: dispatch
description: Start, read, pause, resume or reset the factory-kit dispatcher that builds a ticket list, or a charter's milestones, one fresh headless session at a time, gates each with a script, checks each milestone with hidden scenarios, waits when plan usage is high, and survives kills and restarts; can run builders, verifiers and a first judge on Codex or Vibe worker pools inside a lock proven by doctor.py; hands a run to launchd (launchd.py) and follows it with a tracker (track.py report shows usage, tokens and cost) and a panel with a Pause button. A pause lets the current step finish, then stops the run until it is resumed. Use when a ticket list or an approved charter must run unattended, be paused, or stopped halfway.
argument-hint: run|status|reset|pause|resume <repo> [--slug <slug>] [--tickets FILE]
effort: low
---

# dispatch

Claude Code stays the assistant in charge. Through this skill it starts, reads (`status`) and resets the dispatcher. The script is a plain loop with no LLM: it keeps the heartbeat, moves each ticket through its states and runs each session fresh. `<skill-dir>` below is this skill's folder.

## Step machine

One ticket is in flight at a time, in file order. The ticket's state picks the next step:

```
todo -> build -> gate -> done
          (gate: too big only -> trim -> gate; judge: outside -> wait -> gate)
```

- **build**: a `builder` session writes code for the ticket (one fresh headless session).
- **gate**: scripts only, no model, no cost. Three checks every time: changed files stay inside the ticket's `owns` globs, changed lines stay within `max_lines`, and the ticket's `test` command exits 0. A pass is one commit in the product repo, with the trailer `Factory-Ticket: <id>`. After a passing gate, files outside the ticket's `owns` are restored or deleted before the commit (so a coverage or snapshot file a test writes there disappears), and test output inside `owns` is committed without a size check, so keep `owns` narrow. A fail keeps the last 40 lines of output for the next attempt and quarantines the files the attempt wrote (since 0.6.0 also in `<state>/quarantine/<n>` as the ticket's `kept` files, with a `<n>.json` that names the HEAD they were made on).
- **trim** (0.6.0): when the only failed check is the size, the ticket gets one `trim` session by the builder instead of a failed attempt. Its kept files are put back in the tree first, and the prompt says to make the change smaller without changing what it does. `gate_failures` and the model tier stay as they were. It happens once per ticket (`trimmed`), once more after a `sharpen`, and never for an outside repair (`repair_for`); a suite repair that is only too big does get one. If the trim still fails, the usual rules apply.
- **outside** (0.6.0): a judge may reply `{"action": "outside", "file": ..., "change": ..., "reason": ...}` when the cause is one file the ticket does not own, such as a stale test. `file` is one literal repo path that exists in HEAD, not a glob, not owned by the ticket and not protected. The store adds a repair ticket `repair-<n>` before the others (it owns only that file; its test is the blocked ticket's test) and the blocked ticket goes to `wait`. The repair's build and gate put the blocked ticket's kept files in the tree for the test, and only the repaired file is committed. When the repair is `done`, the blocked ticket is gated again on its kept files without a new build. If the repair is `dropped`, the blocked ticket goes to `needs-user`. A repair that fails its gate is `dropped`, never `needs-user`. A repair ticket may only be sharpened or dropped by the judge. If a later commit changed one of the kept files, the ticket is built again instead. Edits of yours made while the run was stopped are saved first: before kept files are put back, and before a repair's gate discards files it does not own (and that differ from the blocked ticket's kept copy), they are copied to `<state>/quarantine/<id>-r<round>-before[-n]`, and the gate log names the folder.
- **suite** (0.6.0): scripts only. After each ticket commit and at a start, the dispatcher runs the whole test suite. A red run is run once more, and only ids red in both count. A new red test id gets one repair ticket (`todo`, in front of the other tickets) that the script writes with no model call; it owns the failing test files plus the files of the ticket that came before, and its test is the suite command. Limits: a repair's own commit never starts another repair; one test id causes at most 2 repair tickets (`MAX_TRIES`); one repair ticket per suite run; a timeout or a suite that cannot start is only told (`suite-red`), as is a suite that exits nonzero with no test id until the suite has once been green or named a test (`seen` in `suite.json`; a new product with no tests yet, even after a first ticket that adds none). After that, such an exit on a commit with no ticket to blame is told once and the run goes on. A repair passes its gate only when no `suite: ` id (timed out, could not start, exited n) is left. A test file whose path holds `*`, `?` or `[` is never put in a repair's `owns`; with nothing left to own, the test is told. Every stored output line and test id is cut to 500 characters, as is gate output. The check runs after any pending gate, before verify, `final` and `needs-user`.
- **Contract rule**: the repair and judge prompts say that schemas, shared types and docs are the contract and are never loosened to make a test pass; stale test data is what changes.
- **Escalation**: a failed gate retries the build with the next, stronger model of the identity's ladder (builder: haiku, then sonnet). After the second failed gate the ticket goes to the `judge` (opus, read-only). The judge replies with one verdict: `sharpen` (new body, retry), `split` (2-4 child tickets that narrow the owned paths; the parent's full test runs again once every child is terminal) or `drop`. A judged ticket that fails the gate again goes to `needs-user`.
- **First judge** (0.7.0, only when `first-judge` is listed in the config): the second failed gate goes to a `first-judge` first, on a worker pool and another model than the last builder. Its verdict is an opinion. See "First judge and senior judge" below.
- States: `todo`, `build`, `trim`, `gate`, `first-judge`, `judge`, `wait`, `split`, `done`, `dropped`, `needs-user`. `wait` is a ticket blocked on its repair ticket (`waits_for`).
- Loop limits (0.6.0): one trim per ticket; one `outside` verdict per judged ticket; a split parent counts as judged, so its next failed gate goes to `needs-user`; a rebuild happens only when a later commit changed a kept file and clears `kept`; a limit message with no reset time waits 3 times per step (below), then counts as a failed attempt.

## Commands

```
python3 -I <skill-dir>/scripts/dispatcher.py run <repo> --slug <slug> [--tickets FILE] [--identities DIR] [--claude PATH]
    [--state-dir DIR] [--config FILE] [--five-hour-max F] [--weekly-max F] [--limit-wait-ms N]
    [--reset-slack-s 60] [--step-timeout-s N] [--gate-timeout-s 600] [--limit-grace-s 120]
    [--max-budget-usd N] [--max-failures 3] [--heartbeat-s 30] [--max-steps 50]
    [--scenarios-dir DIR] [--suite CMD] [--blind-wait-s 900] [--max-tickets 8] [--max-fix-tickets 3] [--max-verify-rounds 3]
python3 -I <skill-dir>/scripts/dispatcher.py status <repo> [--state-dir DIR]   # prints state.json; exit 2 if there is no state
python3 -I <skill-dir>/scripts/dispatcher.py reset <repo> [--state-dir DIR]    # clears failures and pool blocks, reopens needs-user tickets, status -> "stopped"
python3 -I <skill-dir>/scripts/dispatcher.py pause <repo> [--state-dir DIR]    # asks the run to stop after the current step; takes no lock
python3 -I <skill-dir>/scripts/dispatcher.py resume <repo> [--state-dir DIR]   # clears the request only: "pause cleared" or "no pause was asked"
python3 -I <skill-dir>/scripts/doctor.py check <repo> [--pool P] [--config F] [--state-dir D] [--scenarios-dir D]   # 0.7.0, free; exit 0 ready, 1 not, 2 usage
python3 -I <skill-dir>/scripts/doctor.py canary <repo> --pool P [same flags]      # 0.7.0, run by the user: one real session on that pool
```

`pause` exits 0 and prints one line: `pause asked: <key> finishes first, then the run stops`, `pause asked: the run stops before its next session or verify`, `pause asked: the run is waiting and stops within seconds`, `nothing to pause: the run is done` (no file written), or `pause asked: no step is running; the run will not start until resume`. It exits 2 with `factory: no run at <dir>`, or with `factory: this run's dispatcher is older than 0.5.0 and cannot pause; reinstall its agent first`. See Pausing a run below.

`--suite CMD` is the command that runs every test of the repo (`""` turns the check off). Without it, milestone mode reads the `suite` key of the `json factory-app` block in `docs/architecture.md`, which the planner is expected to write (it starts with `python3`, `node`, `npm` or `npx`); a product with no key has no suite check, and so has tickets mode unless `--suite` is given. A command that the ticket-test rules refuse is a usage error when passed with `--suite`, and a rejected plan when it is in the app block. `--blind-wait-s` (default 900) is the first wait after a rate limit with no known reset time; the next two waits are 4 and 16 times that (about 5 hours in all), then each further limit counts as a failed attempt towards `--max-failures`. A limit with a reset time is never a failure.

`--tickets` seeds `<state-dir>/tickets.json` only when that file is absent. A ticket has `id`, `title`, `body`, `owns` (non-empty list of path globs), `test` (command run from the repo root) and optional `max_lines` (default 200). The repo must be a git toplevel with a clean tree. Each step's timeout is `--step-timeout-s`, else the identity's `timeout_s`; its budget is `--max-budget-usd`, else the identity's `budget_usd`.

Run it in the background (it can sleep for hours) and read `status` to report.

Exit codes: 0 done, paused, needs the user, or stopped by SIGTERM/SIGINT; 1 unexpected error; 2 usage or config error (`factory: <message>` on stderr: no store and no `--tickets`, `<repo>` not a git toplevel, `<repo>` is the repo that holds this plugin, or a dirty tree outside a gate; also `status` with no state: `factory: no state at <path>`); 75 another dispatcher holds the lock.

## Milestone mode (0.3.0)

Milestone mode starts when `<repo>/docs/charter.md` exists and `--tickets` is not given. Otherwise the ticket mode above runs unchanged. Create the repo with `/factory-kit:charter <idea>` (or `python3 -I <skill-dir>/scripts/init_product.py init <charter.md> <dest>`, which prints the `run:` command; it uses `--max-steps 300`). Milestones `m1..mN` come from the charter, in order. The current one moves through:

```
plan -> scenarios -> build -> verify -> done        (verify fails -> fix -> build -> verify ...)
```

- **plan**: a `planner` session (opus) writes `docs/spec.md`, `docs/architecture.md` (with one `json factory-app` block that says how to build, start and reach the app) and a `json tickets` list (at most `--max-tickets`). Checks run in this order: the tickets, then files outside the plan's docs, `package.json` and `package-lock.json` are discarded, then the app block, then `npm install --package-lock-only --ignore-scripts`. A plan is rejected when its `app.build`, `app.start` or `app.cli` command, or any `package.json` script, runs a deploy or provisioning tool (list in the safety notes below). Pass: one commit `<mid>: plan` with the trailer `Factory-Plan: <mid>`, then the tickets enter the store. A rejected plan is quarantined, the reason goes back to the next planner attempt, and it counts as a failure.
- **scenarios**: a `scenario-writer` session (sonnet) reads only the three docs and writes stdlib Python scripts plus `scenarios.json` into the scenarios dir, never into the repo. Any change it leaves in the repo is quarantined.
- **build**: the 0.2.0 loop (build, gate, judge) over the milestone's tickets. Before a build or gate step the dispatcher runs `npm ci --ignore-scripts` itself when `package-lock.json` is new or changed, in tickets mode too. A repo with a `package-lock.json` must git-ignore `node_modules/` and its build output, or the gate sees thousands of untracked files.
- **verify**: scripts only, no model. It runs `npm ci` if needed, builds and starts the app in its own process group, runs the scenarios of this milestone and of every earlier one, and stops the app. A scenario passes on exit 0. A failure keeps only its `SCENARIO:` lines (at most 5 of 200 characters) plus `app:` lines for a build, port or readiness problem.
- **fix**: after a failed verify, a `verifier` session (sonnet, read-only) reads the code and the failure lines and writes at most `--max-fix-tickets` fix tickets. Then build and verify run again. After `--max-verify-rounds` failed verifies the milestone goes to `needs-user` with the note `verify failed <n> times`.

Step keys: `<mid>:plan:1`, `<mid>:scenarios:1`, `<mid>:verify:<n>`, `<mid>:fix:<n>`. The scenarios dir is `<repo parent>/<repo name>.scenarios` unless `--scenarios-dir` names another place; a place inside the repo is a usage error (exit 2). `reset` also reopens `needs-user` milestones (state `build`, verify rounds 0). A charter edited after `milestones.json` exists is ignored until that file is deleted.

### What hides the scenarios, and what does not

- The scenarios dir is outside the repo and outside `.factory/`. Its path is never in a plan, build, judge or fix prompt, and the builder, judge, planner and verifier identities carry deny rules for it (`--disallowedTools`, `Read(//<dir>/**)` form). The scenario writer's session logs go to `<scenarios dir>/sessions/`, never under the repo, because they hold the scenario source. Rejection and error text in the repo shows `<scenarios>` instead of the path. This is a best effort, not a guarantee: the rules are unproven by a real run (next point) and builder test code can still read the folder. Builders run Bash only for their ticket's test command.
- **These permission rules are not proven by a real run yet.** The rule form comes from Claude Code's documentation, not from `claude --help`, and no test can show that a real session honours it. Treat the first real run (`e2e_idea.py`) as the check.
- A builder's own test command can still read the scenarios dir through the code it runs, and it can reach the network.
- **Builders are not network-isolated.** The identities offer no WebFetch or WebSearch, Bash is limited to the test command and installs, `curl`, `wget`, `cdk deploy`, `cdk bootstrap` and `cdk destroy` are denied, and a ticket whose test is an install or deploy command is rejected. That is all; the test command itself may call the network.
- Package install scripts never run unattended: `npm ci` and the lock step both use `--ignore-scripts`, so a package that needs its postinstall will not work. The dispatcher sets `npm_config_yes=false`, so `npx` downloads are blocked. A ticket test or `package.json` script that runs `npx`, `npm exec` or `npm x` with `-y` or `--yes` (also combined, like `-yq`) or with any `npm_config_yes` setting is rejected.
- Agent config is protected at any depth, case-insensitively: any `.claude` or `.git` folder, and files named `.mcp.json`, `CLAUDE.md` and `CLAUDE.local.md`. With worker pools (0.7.0) the agent-config names of the routed tools are protected at any depth too: Codex `.codex`, `.agents`, `agents.md`; Vibe `.vibe`, `agents.md`. A hand-written ticket may edit agent config it names exactly in `owns` (a literal path such as `CLAUDE.md`); anything protected that a glob alone covers is discarded. Generated (milestone) tickets may not own agent config at all. The gate discards protected files before the tests and again right before the commit, so files a test writes are caught too. New git-ignored agent-config files (for example `.claude/settings.local.json`) are deleted at the gate; ones that existed when the run last had no ticket in flight, and a literally owned git-ignored file, are kept. After a kill with a ticket in flight (building, trimming or at its gate) the earlier snapshot is reused, so ignored config you add before the restart is discarded; after a pause it is kept. A gate whose only changes were protected files fails instead of committing nothing. A stale app left by an interrupted verify is recognised by its start time, read in UTC.
- Plans and ticket tests may not run deploy or provisioning tools, directly or via `sh -c`, wrappers (`env`, `sudo`, ...), `npx`, `bunx`, `pnpm` or `yarn` `dlx`/`exec`, `npm exec`/`x`, or `yarn`/`pnpm`/`bun <tool>` directly, and also through shell flag clusters like `bash -lc` and package-name spellings (`firebase-tools`, `netlify-cli` or `ntl`, `@railway/cli`, `tofu`): `cdk` or `aws-cdk` (`deploy`, `bootstrap`, `destroy`), `sam deploy`, `terraform apply`/`destroy`, `pulumi up`/`destroy`, `serverless` or `sls deploy`, `vercel` (except `dev`, `build`), `netlify deploy`, `firebase deploy`, `fly` or `flyctl` (`deploy`, `launch`), `wrangler deploy`/`publish`, `railway up`, `kubectl apply`/`create`, `helm install`/`upgrade`, `docker push`, `npm publish`, `pnpm`/`yarn`/`bun publish` (and `yarn npm publish`), `yarn workspace <w> <tool>`, a package script named `deploy` (`npm|pnpm|yarn|bun run deploy`), and any use of `heroku`, `gcloud`, `az`, `aws`, `stripe`. Package-manager option flags such as `--filter`/`--cwd` are skipped, so `pnpm --filter aws test` is not a deploy. `cdk synth` is allowed; `npx`/`npm exec` with `-y` or `--yes` is refused. These are spelling checks, not a wall: the real protection is running the dispatcher with no cloud credentials until the phase 2 sandbox.
- Scenarios are stdlib HTTP and CLI checks with no browser. UI behaviour is covered only by the builders' own tests.
- Run the dispatcher without AWS or other cloud credentials in its environment: sessions inherit it.
- Stack (the user's decision): Python stdlib, Node, React, HTML/CSS and popular npm UI libraries (MUI, Tailwind and others), with exact versions in `package.json`. A charter whose stack lists `web` must also list `node`. AWS only as CDK in TypeScript, checked with `cdk synth` and assertion tests that need no credentials.
- **Deploys are never run**: no deploy or provisioning tool (list above) and no AWS hosting, until the phase 2 spend gate exists, and then only with human approval. The planner lists such needs under `## Needs approval` in `docs/architecture.md`, with the local stand-in used.

## Identities

A role is one short file in `<skill-dir>/identities/`, or in the `--identities` folder: `builder.md`, `judge.md`, `planner.md`, `scenario-writer.md` and `verifier.md`. Each has a `# <role>` line, a fenced `json identity` block (tools, permission rules, owned paths, model ladder and effort per backend, budget, timeout, system mode) and then the role prompt. The prompt goes into the system prompt and replaces the default one (set `"system": "append"` to append instead). The `-p` text is only the ticket: working directory, id, title, body, owned paths, test, size limit, and on a retry the last gate output. Sessions run with `--safe-mode`, strict MCP config, no slash commands, `dontAsk` permissions and only the identity's tools and rules, so a builder can edit only its owned paths and run only its test command. `effort` gives one level per model of the ladder (`low` to `max`; `medium` when absent). It is always passed as `--effort`, and `CLAUDE_EFFORT` and `CLAUDE_CODE_EFFORT_LEVEL` are dropped from the session's environment, so a worker never inherits the effort of the session that started the run. The optional `denied` list adds deny rules; `{repo}` and `{scenarios}` in a rule become absolute paths.

## config.json

Default `<state-dir>/config.json`, written on first run. With no `pools` key it is exactly this, and every step runs on Claude as in 0.6.0:

```json
{"version": 1,
 "routing": {"default": "claude", "roles": {}},
 "backends": {"claude": {"limits": {"five_hour": 0.85, "seven_day": 0.70}, "limit_wait_ms": 60000}}}
```

Routing is by role: `routing.roles.<role>` names the pool or an ordered list of pools, else `routing.default`. A backend waits when a window reaches its limit (fraction of the allowance) until that window resets. A file with the old `routing.steps` key is rejected.

### Pools (0.7.0)

`references/config.pools.json` is the shipped example. Copy it to `<state-dir>/config.json` and edit it:

```json
{"version": 1,
 "routing": {"default": "claude-plan",
   "roles": {"builder": ["vibe-plan", "chatgpt-plan"], "verifier": ["vibe-plan", "chatgpt-plan", "claude-plan"],
             "first-judge": ["chatgpt-plan", "vibe-plan"]}},
 "pools": {"claude-plan": {"backend": "claude"},
   "chatgpt-plan": {"backend": "codex", "network": true},
   "vibe-plan": {"backend": "vibe"}}}
```

- A pool is one account on one tool: `{"backend": "claude" | "codex" | "vibe"}` plus optional keys. Each default is one line to change:
  - `root`: the pool's own folder, default `~/.factory-pools/<pool>`. Its `home` subfolder is `CODEX_HOME` or `VIBE_HOME`, so a worker never uses your own tool settings. Also holds `lock`, `verified.json` and the lock profiles.
  - `binary`: absolute path of the tool. Default: Codex `FACTORY_CODEX`, then `codex` on PATH, then the ChatGPT app's copy; Vibe `FACTORY_VIBE`, then `vibe` on PATH, then `/opt/homebrew/bin/vibe`.
  - `network`: default `true`; Codex only. `false` needs a new canary.
  - `limits`: fractions of the allowance, like the Claude backend's. Default Codex `five_hour`, `seven_day`, `thirty_day` 0.9. Vibe `{}`: its allowance cannot be read, so only a limit it reports shows.
  - `models`: `{"builder": ["gpt-6.2-sol@medium", "gpt-6.2-sol@high"]}`, entries `model@effort`, first the first try, then the stronger retry (the last entry repeats). Defaults, Codex: builder `gpt-6.2-sol@medium`, `gpt-6.2-sol@high`; verifier `gpt-6.2-sol@medium`; first-judge `gpt-6.2-sol@high`. Vibe: builder `mistral-5-0-flash@high`, `mistral-5-0-flash@max`; verifier and first-judge `mistral-5-0-flash@high`. Efforts: Codex low, medium, high, xhigh, max, ultra; Vibe low, high, max.
  - `deny`: more private paths. `allow`: absolute folders outside the repo the workers may read, never write (default none; a change needs a new canary). `max_turns`: Vibe, default 100.
- A routing value is a pool name or an ordered list; `claude` means `claude-plan`. With no Claude pool in `pools`, `claude-plan` is added. `first-judge` never uses `routing.default`: not listed means no first judge.
- Exit 2 (`BackendError`) for: an unknown pool, backend or key; a worker backend routed with no `pools` key; `planner`, `scenario-writer` or `judge` on a worker pool; `first-judge` on a Claude pool; a worker role with no models; an effort the backend does not have; a relative `allow` path.
- **A step never falls back to Claude unless `claude-plan` is in that role's list.** A role that is not listed uses `routing.default`.

### Choosing a pool

For each step the dispatcher takes the first pool in the role's list that is ready: not off, proven (below), not blocked, below its limits, and not held by another process. Then:

- A limit with a real reset time blocks that pool until then; the next pick falls back to the next pool at once. If no pool is ready and one comes back, the run sleeps until the first one (`sleeping`). If none can come back, the run ends `needs-user` with kind `pool-off`, listing each pool's reason and what to run.
- A limit or an `unavailable` outage with no reset time counts against `limit_hits`, one count per step key across all pools, and the pool waits 1, 4 and 16 times `--blind-wait-s`; after 3, each one counts as a failed attempt. A reset time counts only if a window is `rejected` or over its limit, else it is a blind hit.
- Signed out (or a wrong match of it): the pool is off until its sign-in file changes. A worker pool keeps its blocks and its off state over a restart; a Claude pool clears them at start. `reset` clears each pool's `blocked_until`, `blind`, `why`, `off`, `off_mark` and `told` (usage and limits stay); the proof is asked again at once, so an unproven pool is still refused.
- A pool held by another run (its `lock` file) waits 60 seconds (`in-use`).
- A worker's own error text goes to `<state-dir>/pool-errors.jsonl` (`t`, `pool`, `seq`, `class`, `text`, at most 2000 characters), never into the report.

### Proof of the lock

A worker pool runs only when `<root>/verified.json` holds a canary pass for this exact setup: backend, real binary path, the first line of `<binary> --version`, the repo and the lock profile (which holds `deny`, `allow`, `network` and the scenarios and state folders). Anything missing, unreadable or different is `not-verified` and the pool is skipped. Each pool is also probed for free (no model) under its lock once per process, for the write and the read-only profile; a failed probe is `probe-failed`. `check` and the dispatcher use the same test. A record needs at least one other-project folder to have been tested.

WHY words, used in the report, `state.json` and `pool-off`: `no-binary`, `no-sign-in`, `pay-as-you-go` (a Codex sign-in made with an API key), `not-verified`, `probe-failed`, `signed-out`, `in-use`, `limit`, `unavailable`, `repo-config` (a Codex repo with its own `.codex/config.toml`; remove the file, no canary needed).

`doctor.py check` prints one line per item (`ok` or `no`, the pool, the item and what to do), the exact sign-in command (`CODEX_HOME=<home> <codex> login`, `VIBE_HOME=<home> <vibe> --setup`) and the canary command. It starts no model and writes nothing in the repo; when the lock cannot start it prints the last line the lock said (never kept in state, the report or alerts: the WHY stays `probe-failed`); it makes each pool's home folder (mode 0700) so the sign-in command works, which the dispatcher never does. Both commands name a `repo-config` before any probe. `doctor.py canary` takes the dispatcher's lock; it refuses on a pause, a dirty tree, a failed free probe, or when no other project folder can be listed beside the repo. It plants a file with a random secret in the scenarios folder, in `<state-dir>` and, when the repo's parent is guarded, in a new folder `factory-canary-<id>` made after the lock profile is written. It then starts one real session as a builder, which runs `.factory-canary/pool_probe.py` (a copy, since the plugin may lie under a blocked folder) and opens the planted files with its own file tool. It passes only if the session is clean, `result.json` exists and passes, and the secret is absent from the log, stderr, the answer, the result and the pool's `home`. No result file is "no answer", never a pass. Everything it made is removed in `finally`; leftovers of a killed canary are listed in `<root>/canary-pending.json` and removed by the next one. Run by the user only, never by launchd (it lists folders, which can raise a macOS permission prompt there).

### What the lock blocks (both tools, no key turns it off)

- Your other projects: your home folder and every folder from home to the repo (and to each git dir and `allow` path) are guarded; each keeps open only the next path part, plus in home `Library`, `Applications` and dot names. Folders made later are blocked too. A repo outside home has its parent guarded unless it is `/`, a temp folder, `/Volumes`, `/opt`, `/usr`, `/private` or `/Users/Shared`.
- Browser data and private folders: iCloud Drive, `~/Library/CloudStorage`, `Keychains`, `Cookies`, `HTTPStorages`, `WebKit`, `Safari`, and for Safari, Chrome, Chromium, Firefox, Edge, Brave, Arc, Vivaldi, Opera, Orion, Zen, Dia and Comet their folders in `Application Support` and `Caches`; `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.config/gcloud`, `~/.netrc`, `~/.codex`, `~/.vibe`, `~/.gemini`, `~/.claude`, `~/.claude.json`, `~/.factory-pools`, the pool's `root`, and each `deny` path.
- The scenarios folder (also before it exists), `<state-dir>`, `<repo>.logs`. `.git` and each git dir of a worktree can be read, never written; a worktree's main checkout stays blocked.
- The repo, the pool's `home` and `root` (and the folders above them) cannot be moved or replaced by the worker, so `.git` and `<state-dir>` cannot be carried out from under their rules; files inside stay writable. The probe spec has `anchors` (those three folders) and the result `moved` (must be present and empty, with `move` in `tried`): it asks to rename each onto its own parent, a non-empty folder, so an allowed rename answers `ENOTEMPTY` and moves nothing, a closed one `EPERM` or `EACCES`, and any other answer counts as moved. A repo in a temp folder is not supported (workers can write there). Files the worker can write (`result.json`, anything in `home`) are read without following a link or waiting on a pipe, and the factory writes there only through random-named files.
- `allow` paths are read only. An `allow` path that is, holds or lies in a blocked path, or holds the repo or home, is refused. A kept name with a character outside `[A-Za-z0-9 ._@+~,-]` is refused too.
- No way out through macOS: in Vibe `launchctl`, `open`, `osascript`, `at`, `batch` and `crontab` cannot start (`(deny process-exec*)`, `appleevent-send`, `lsopen`, `job-creation`); in Codex they may start, but stay inside the lock. The probe tests the escape: `osascript` must not return a protected file, and `launchctl submit` must fail.
- Not covered: other dot folders in home and the rest of `~/Library`; on Codex the names (not the contents) of folders on the way to the repo, on Vibe not even the names; the internet; the gate, which runs outside the lock; a Vibe session can read its own key; ignored files such as `node_modules`.
- Codex is refused in a repo that has `.codex/config.toml`: a `sandbox_mode` there would switch the profile off silently. `BackendError`: `codex: <repo>/.codex/config.toml could switch the lock off: remove it, or leave this pool out`. `check`, the canary and `pool-off` name it as `repo-config`; the pool comes back by itself once the file is gone.
- Codex: the lock is a `factory` permission profile in `<home>/config.toml`, rewritten before each call; argv never has `--sandbox`, `-s`, `--ignore-user-config`, `--ephemeral` or `-c`. Vibe: `sandbox-exec -f <root>/profile.sb` (`profile.ro.sb` for read-only roles); `--auto-approve` is only built behind that prefix, never `--trust`.

### First judge and senior judge

`first-judge` is a role with its own identity (`identities/first-judge.md`: read-only tools, no `models`). Step key `<ticket>:first-judge:<round>`. State `first-judge`; ticket keys `first_judged` and `advice`.

| Event | Claude only | With a first judge |
|---|---|---|
| second failed gate | `judge` | `first-judge` |
| `sharpen`, `split`, `outside` | `judged` | `first_judged` (split: children too), `judged` stays false |
| `drop` by the first judge | - | `judge`, its text in `advice` |
| next failed gate after `first_judged` | - | `judge` at once |
| next failed gate after `judged` | `needs-user` | `needs-user` |

- The ladder: build, retry at the higher effort, first judge on another model, one build, senior judge, one build, `needs-user`.
- The first judge is only an opinion and never drops a ticket. It runs on a pool whose model differs from the last builder's (`ticket.model`, compared without the effort). With no ready pool, no other model, or `MAX_FIRST_TRIES` (2) failed sessions, `skip_first_judge` hands the ticket to the senior judge. It never sleeps. A kill is not a try.
- `advice` goes only into the senior judge's prompt (`An earlier judge said: ...`, marked as another model's opinion). It never reaches `note`, a message, the report or a notify line. `reopen` clears `first_judged` and `advice`.
- The senior judge (`judge`, Opus) stays on Claude. With no Claude pool ready, building goes on: another ticket's step is taken while at most `MAX_PASSED` (2) tickets stand in `judge` and none is a repair ticket, and a builder pool is ready. `park()` puts tickets in `build` back to `todo`.
- With no first judge listed, the ladder is 0.6.0's.

### Labels

`<backend>/<ticket or milestone>`, for example `codex/m1-login`. Per ticket: `pool`, `worker` and `model` (all `""` by default), set together by `Store.assign(tid, pool, worker, model)` in one save before a build or trim session starts. `state.step` and each `runs.jsonl` line gain `pool` and `worker` (`worker` is `""` on Claude). A new run outcome is `unavailable`. The commit trailer gets `Factory-Worker: codex/<ticket>` on the line after `Factory-Ticket`, for a worker pool only. `gates.done_ids` still finds the ticket.

### Adding a model

One file and a config entry, nothing else in the loop. Write `backend_<name>.py` in the scripts folder (name `[a-z][a-z0-9_]*`) with an object `BACKEND` that has `name`, `default_limits`, `efforts`, `default_models`, `agent_files`, `resolve_binary`, `signin`, `isolation_text`, `sandbox_launch` and `launch` (see `backends.WorkerBackend`), a fake of the tool and tests as in `test_backend_codex.py`. It imports on first use. Add a pool with `"backend": "<name>"` and list it in `routing.roles`. Add its sign-in command to `SIGNIN` in `doctor.py`, or `check` prints only `sign in`. Run the canary. Its lock must pass the same probe: `launch` must keep `iso.denied`, `iso.private` and `iso.guards` out of reach.

### Lanes, later

Not built. One dispatcher still assigns from `tickets.json`. A lane would claim a ticket by writing `worker` and the state `build` in one save, as `Store.assign` does for one ticket.

## State files

State dir: `<repo>/.factory/` (holds a `.gitignore` of `*`).

- `lock`: one dispatcher per state dir.
- `milestones.json` (milestone mode): per milestone `id`, `outcome`, `state` (`plan`, `scenarios`, `build`, `fix`, `done`, `needs-user`), `verify_rounds`, `tickets`, `verify_failure`, `last_failure`, `note`. After a crash the store is synced from it at start.
- `ignored-protected.json`: snapshot of git-ignored agent-config files present at start; reused while a ticket is in flight so a restart cannot keep files a build wrote.
- `verify.jsonl`: one line per verify (t, key, milestone, ok, passed, failed ids).
- `tickets.json`: the store, written atomically. Each ticket also holds `state`, `round`, `tier`, `gate_failures`, `judged`, `last_failure`, `commit`, `parent`, `note`, and since 0.6.0 `trimmed` (the one trim was used), `kept` (folder under `<state>/quarantine` with the files of the last failed gate), `restore` (the next gate first puts the kept files back), `waits_for` (the repair ticket, in `wait`), `repair_for` (an outside repair: the blocked ticket's id) and `repairs` (a suite repair: the test ids that must turn green). Since 0.7.0 also `pool`, `worker`, `model` (who builds it), `first_judged` and `advice` (the first judge's text, for the senior's prompt only). A file from 0.4.1 or 0.5.0 loads with these at their defaults.
- `suite.json` (0.6.0): the last check, `{"version", "cmd", "sha", "ok", "red"}`; a check is due when the command or HEAD differs from it. `suite.jsonl`: one line per check (`t`, `key` `suite:<sha7>`, `sha`, `after`, `ok`, `red` count, `new` ids, `repair`, `told` ids).
- `pause`: present while a pause is asked, with `{"t": <epoch>}`. Only `resume` and a run that ends `done` remove it; `reset`, SIGTERM and a crash keep it.
- `state.json`: status (`running`, `sleeping`, `paused`, `needs-user`, `done`, `stopped`), the current step (key, ticket, role, kind, backend, pool, worker, model, attempt), `last_beat`, `sleep_until`, usage, failures, completed keys, one message line. Since 0.5.0 it also holds `pausable` (true), `limits` (the limits in force, after CLI overrides) and `script` (the gate or verify in flight, else null). Since 0.7.0, with a `pools` key in the config, it holds `pools`: per pool `backend`, `usage`, `limits`, `blocked_until`, `why` (a WHY word), `blind`, `off`, `off_mark`, `told`; `usage`, `limits` and `sleep_until` stay keyed by backend. A 0.6.0 state file has no `pools`: `claude-plan.usage` is taken from `usage.claude`. Since 0.6.0 it also holds `limit_hits` (`{"<step key>": n}`, rate-limit waits with no reset time; cleared on progress and by `reset`). `last_beat` is written at start with the message `started`. A paused run has `step` null and the message `paused: <text>`. A `step` still set at startup means the last run did not finish cleanly: it is killed, quarantined and re-run. A `script` of kind `suite` or `verify` still set at startup (no ticket at its gate) means it was killed: what it left in the tree goes to `quarantine/<key>-killed`. A restoring gate whose tree holds changes (edited while the run was stopped) first saves them in `quarantine/<id>-r<round>-before`, and says where in the first line of its `gates.jsonl` entry.
- `notify.log` (also on stderr): `<utc> factory <slug>: <kind> — <text>`, with kind one of `auth-expired`, `step-failed`, `needs-user`, `driver-error`, `backend-error`, `paused`, `suite-red` (0.6.0: tests are red and the factory will not repair them again, or a dropped suite repair left some red), `files-moved` (0.6.0: a restart after a kill moved uncommitted files, maybe yours, to `quarantine/<key>-killed[-n]`; the text gives the count and the folder), `pool-off` (0.7.0: a worker pool went off, or the run stopped because none is left; the text is `<pool>: <why>; <what to run>`, told once per pool), `done`. The `paused` text is `paused — to go on: <the launchd.py resume command>`. The `done` text is `<d> tickets done, <x> dropped` (milestone mode: `<n> milestones verified, <d> tickets done, <x> dropped`); `needs-user` lists `id (note)` per blocked ticket, or `<mid> (verify failed <n> times)` per milestone.
- `runs.jsonl`: one line per session (seq, key, ticket, role, backend, pool, worker, model, effort, attempt, start, end, exit, killed, clean, cost_usd, tokens, quarantined, outcome; `unavailable` is an outcome since 0.7.0). `tokens` is `{input, cache_write, cache_read, output}`, or null when the session gave no figure; a line written before 0.5.0 has no `tokens` key.
- `gates.jsonl`: one line per gate (t, key, ticket, ok, size, changed, discarded (paths only), first 10 lines, commit).
- `pool-errors.jsonl` (0.7.0): one line per failed worker session, `{t, pool, seq, class, text}`; the tool's own error text, which the report never shows.
- `steps/`: raw stream and stderr per session, except scenario-writer sessions, whose logs go to `<scenarios dir>/sessions/`; `quarantine/`: files an unclean session or a failed gate left.

Beside the repo, in `<repo parent>/<repo name>.logs/` (launchd and tracker only): `dispatcher.out.log` and `dispatcher.err.log` (the agent's stdout and stderr), `timeline.md` (one line per tracker event) and `track.json` (the tracker's cursor).

Ticket step keys are `<ticket>:<kind>:<round>`. A commit with a `Factory-Ticket` trailer that the store has not recorded is reconciled to done at start, so a crash between commit and save loses nothing.

On `auth-expired`, run `claude setup-token` once for a long-lived login, then start again. On `step-failed` (3 failures), look at the step log, fix the cause, then `reset` and `run`. On `needs-user`, read the note, fix or reword the ticket in `tickets.json`, then `reset` and `run`. On `pool-off`, run what the text says (sign in again with the printed command, or `doctor.py canary`); signing in and the canary are yours to run, not a tracker's. Setup steps for a new pool are in `docs/how-it-works.md`.

## launchd

```
python3 -I <skill-dir>/scripts/launchd.py install <repo> --slug <slug> [--claude PATH] [--python PATH] [--path STR]
    [--now] [--swap-poll-s 5] [--swap-timeout-s 3600] [--dry-run] [-- <dispatcher run flags, e.g. --max-steps 300>]
python3 -I <skill-dir>/scripts/launchd.py uninstall --slug <slug> [--now] [--swap-poll-s 5] [--swap-timeout-s 3600]
python3 -I <skill-dir>/scripts/launchd.py status --slug <slug>      # one JSON line
```

Exit 0 ok; 1 launchctl failed, the agent did not load or unload, or the swap timed out (nothing changed); 2 usage error (`launchd: <message>` on stderr). After `--` go only dispatcher `run` flags, never `--slug` or `--state-dir` (launchd runs assume `<repo>/.factory`).

`install` refuses a repo, python or `~/.factory-kit` under `~/Documents`, `~/Desktop`, `~/Downloads` or iCloud (launchd jobs cannot read them). It then:

- copies this skill to `~/.factory-kit/copies/<slug>-<version>` (old copies are kept) and writes `~/Library/LaunchAgents/com.factory-kit.<slug>.plist`; the label is per product;
- sets HOME, a PATH that holds `claude`, node and python, and AWS variables that point at `/dev/null`; the job runs `caffeinate -is` in front (awake on mains power; closing the lid still stops work);
- logs to `<repo parent>/<repo name>.logs/`;
- starts the job through `launchd_wrap.py`, which runs the dispatcher, forwards stop signals to it, keeps its exit code (launchd restarts it after a failure, at most every 300 s, not after a clean exit) and, when the run ends `done`, removes the plist and the agent;
- if the agent is already loaded, swaps at a step boundary: it waits until the step in flight ends, then stops the old agent and loads the new one. It also ends the wait early if the agent's pid goes away. `--now` skips the wait; past `--swap-timeout-s` nothing changes (exit 1). Because the wait can last as long as one step, run `install` in the background.

`--dry-run` prints the plist and writes nothing. Output ends with `installed <label>`, `plist:`, `copy:`, `logs:` and a `track:` line with the wait command. `uninstall` waits the same way, removes the agent and the plist and keeps the copy.

To resume after `needs-user` or `stopped`: fix the cause, run `dispatcher.py reset`, then `launchctl kickstart gui/$(id -u)/com.factory-kit.<slug>`. A `paused` run needs only `launchd.py resume` (below).

### Pausing a run (0.5.0)

`dispatcher.py pause <repo>` writes `<repo>/.factory/pause`. The dispatcher looks for it between steps, so the current session and its gate or verify finish first. Then it moves any stray files to `.factory/quarantine/pause-<n>`, puts a ticket left in `build` back to `todo`, sets the status `paused` and exits 0. A run that is waiting for a usage window stops within seconds. A paused run starts nothing, also at the next login, until it is resumed.

Since 0.6.0 the pause waits for any gate, also the gate of a blocked ticket after its repair. It also waits for a suite check that follows a ticket's own commit; a red result only adds the repair ticket, and then the run stops. A suite check that is due at a start, after a plan or after a commit of yours does not run: the run stops, and the check is the first step after resume. If the next step is a build, trim, judge, plan, scenarios, verify or fix, the run stops instead of starting it. A paused run keeps its kept files under `<state>/quarantine`, and a trim in flight goes back to `trim` so it sees its files after the resume.

```
python3 -I <skill-dir>/scripts/launchd.py resume <repo> --slug <slug> [--wait-s 20] [--poll-s 0.5]
```

This is the one command to resume, and also to cancel a pause that has not landed yet. `<repo>` is needed because the slug alone does not name the repo. It prints one line and exits 0:

- `nothing to resume: the run is done`
- `pause cancelled: the run goes on` (the step was still running; no restart)
- `pause cleared; no launchd agent <label> is loaded: start the run again the way you started it`
- `resumed <label>: <status>`
- `started <label>; it has not reported yet`

Exit 2: no `.factory` in the repo, or the installed plist names another repo. Exit 1: the kickstart failed, the old process did not exit in time, or it started but did not get going (the message names the last exit code and `dispatcher.err.log`). `install` on a paused run ends with a `paused:` line that names this command.

An agent installed before 0.5.0 cannot pause: `pause` refuses with exit 2. Reinstall it first; the swap happens at a step boundary.

### Following a run

```
python3 -I <skill-dir>/scripts/track.py summary <repo> [--label L]
python3 -I <skill-dir>/scripts/track.py wait <repo> [--label L] [--interval 30] [--stall-s 900]
python3 -I <skill-dir>/scripts/track.py report <repo> [--json] [--last N]
```

`summary` prints the state now. `wait` blocks until something new happens and prints one line per event: tracking started, alerts from `notify.log`, verify results, milestone changes (with a digest when done), status changes, `stalled:` (no heartbeat for `--stall-s`), and launchd changes (`agent loaded`, `agent unloaded`, `plist removed`, `started the job again`). Exit 0 events printed; 3 `end: run done and no launchd agent left` (stop); 2 no `.factory` in the repo. `paused` is a status change like any other: no stall, no exit 3. `wait` writes only `timeline.md` and `track.json` in the logs folder. `--label` defaults to the label from the state's slug.

`report` prints usage and progress: status, step, pause, milestones, tickets, plan windows against their limits, tokens and cost in total, by role and by model, and the last N operations (default 10, 0 to 50). Sessions with no figure show as `unknown` and are not counted as zero. `--json` prints the same as one JSON object (the panel reads it). It writes nothing and never calls `launchctl`; exit 2 with `track: no .factory in <repo>`. It leaves out scenario ids and gate output.

From a session that can start sub-sessions (the Claude desktop app), start one on `haiku`, with its effort set to `low` (it inherits yours otherwise), with `<skill-dir>/references/tracker-brief.md`, giving the repo, the slug and the skill dir. One tracker per run: two share one cursor and split the events. The tracker may also pause and resume, but only when the user asks in their own words. From anywhere else, tell the user to run `track.py summary` or `track.py report`.

### Panel (0.5.0)

A panel beside the chat shows usage, progress and the last operations, with buttons Pause after this step and Resume. It refreshes every 5 seconds.

- It needs factory-kit installed at user scope (`claude plugin install factory-kit@adrien-skills --scope user`), because the tracker sub-session opens in another folder.
- It opens by itself when a session runs `track.py wait <repo>`. `/factory-panel <repo>` opens it again, also after you close it by hand; a closed panel is not reopened by the next `wait`.
- A terminal needs 144 columns to open it unasked.
- It has been tried only in simulated windows, so check it once in the real desktop app. The typed commands above do the same job without it.

## Fixture and manual end-to-end run

`<skill-dir>/fixtures/textkit/tickets.json` holds three tickets (`slugify`, `durations`, `cells`) for a small Python product. Tests build it in a temp repo and drive the dispatcher with a fake `claude`; they spend nothing.

`python3 -I <skill-dir>/scripts/e2e_textkit.py --confirm-spend` runs those tickets with the real `claude` (about USD 1). It prints the status, cost per ticket and the spec, guard and hidden scores. Without the flag it only prints the plan and exits 2.

`python3 -I <skill-dir>/scripts/e2e_idea.py --confirm-spend [--charter FILE] [--workdir DIR]` creates a product from a charter (default: the `fixtures/idea/charter.md` fixture), runs the dispatcher in milestone mode with the real `claude` and prints the status, the milestone states and the cost. It spends plan allowance (opus planner sessions among them) and has not been run yet. Without the flag it only prints the plan and exits 2. Run it without cloud credentials in the environment.
