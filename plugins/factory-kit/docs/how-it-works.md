# How factory-kit works

For people who want to see what the factory does while it runs. Agents should read
[`skills/dispatch/SKILL.md`](../skills/dispatch/SKILL.md), which holds the exact rules, flags and
file formats.

The factory turns an approved charter into a product repo, one milestone at a time. A plain Python
loop decides every next step from the state of milestones and tickets; models only plan, write
hidden checks, build and judge.

## The parts

![factory-kit components](diagrams/components.svg)

- **Dispatcher** (`skills/dispatch/scripts/dispatcher.py`): a loop with no model. It keeps a
  heartbeat, moves milestones and tickets through their states, and runs one step at a time.
- **Claude sessions**: each step is a fresh headless session with one role, read from a short
  identity file in `skills/dispatch/identities/`. A builder may edit only its ticket's owned paths
  and run only its ticket's test.
- **Worker pools**, optional (0.7.0): builder, verifier and first-judge sessions may run on Codex
  or Vibe instead, each inside a lock. See "Worker pools" below. Planner, scenario writer and
  senior judge always run on Claude.
- **Gate and verify**: scripts. They decide pass or fail and cost nothing.
- **Product repo**: the code and `docs/` (charter, spec, architecture), with one commit per
  ticket carrying a `Factory-Ticket` trailer.
- **`.factory/`** inside the repo, git-ignored: the dispatcher's state, logs and alerts.
- **Scenarios dir**, beside the repo (`<repo>.scenarios`): hidden acceptance checks the builders
  are not allowed to read.
- **launchd agent**, optional: keeps the dispatcher running when no Claude session is open.
  `scripts/launchd.py` installs it, and a wrapper removes it when the run is done.
- **Tracker**, optional: `scripts/track.py` and a cheap Claude session that reports
  each important event of a run (alerts, stalls, restarts). It can also pause and resume the run,
  but only when you ask.
- **Panel**, optional: a window beside the chat with usage, progress and Pause and Resume buttons.

## One milestone

![One milestone](diagrams/milestone.svg)

1. **Plan**: an Opus planner updates `docs/spec.md` and `docs/architecture.md` and lists the
   tickets (at most `--max-tickets`, default 8).
2. **Scenarios**: a Sonnet session that reads only the three docs writes stdlib Python checks into
   the scenarios dir. It never sees the code, so the code cannot be shaped to the checks.
3. **Build**: the ticket loop below, for every ticket of the milestone.
4. **Verify**: a script builds and starts the app, then runs this milestone's checks and those of
   every earlier milestone.
5. **Fix**: on a failed verify, a read-only Sonnet verifier writes up to 3 fix tickets, then build
   and verify run again. After 3 failed verifies the milestone waits for you.

## One ticket

![One ticket](diagrams/ticket.svg)

- The **gate** checks three things: changed files stay inside the ticket's `owns`, changed lines
  stay under `max_lines`, and the ticket's test exits 0. A pass is one commit.
- The **first fail** retries with the next, stronger model (Haiku, then Sonnet), showing it the
  last 40 lines of gate output.
- The **second fail** goes to an Opus judge, which can sharpen the ticket, split it into 2 to 4
  narrower tickets, or drop it. With a first judge set up (see "Worker pools"), it goes to the
  first judge, and the Opus judge is the senior judge that comes after.
- A judged ticket that **fails again** waits for you: fix or reword it, then `reset` and `run`.
- A ticket that fails **only on size** gets one **trim**: a builder session shortens the change
  and keeps what it does. It is not counted as a failed attempt. An outside repair never gets one; a suite repair that is only too big does.
- The judge may answer **outside**: the real cause is one file the ticket does not own, such as a
  stale test. A repair ticket for that file goes first, and the blocked ticket waits. When the
  repair is done, the blocked ticket is gated again on its kept files. If the repair fails, it is
  dropped, and only the blocked ticket asks you.
- After each commit, a **suite** script runs every test of the repo. A test that is red twice gets
  a repair ticket before the next ticket. A repair never causes another repair, and one test
  causes at most two. Timeouts are only reported (`suite-red`). The command comes from the
  `suite` key of the plan's app block, or from `--suite`. With neither, the check is off.
  A product with no tests yet stays quiet: a suite that exits nonzero and names no test causes no
  repair until it has once been green or named a test (`seen` in `suite.json`, set for good). After
  that, the same exit on a commit of yours, with no ticket to blame, is told once (`suite-red`) and
  the run goes on building tickets. A test file whose path holds `*`, `?` or
  `[` is only reported. A timed-out suite is never a pass for a repair.
- A run that is killed or stopped keeps what you wrote in the two cases below, not in general. Agent
  config (`CLAUDE.md`, `.claude/`, `.mcp.json`) changed while a ticket is at its gate is discarded,
  and only its path is logged. If you edit a blocked ticket's files while the run is stopped, they are saved in `quarantine/<id>-r<n>-before` (the gate log names it) before
  the kept files are put back. The same holds for an outside repair that stands at its gate: files
  it does not own that differ from the blocked ticket's kept copy are copied to
  `quarantine/<id>-r<n>-before` (the gate log names it) before they are discarded. Leftovers of a
  suite or verify killed mid-run go to `quarantine/<key>-killed` (`-killed-2` and so on: a folder is
  never reused), so a restart is not refused for a dirty tree; if anything was moved, a
  `files-moved` alert says how many files and where, since one of them may be yours.
- Repairs follow one rule: schemas, shared types and docs are the contract. When test data is
  stale, the test data changes.

## Pacing and safety

- Each role has a fixed reasoning effort: high for Opus, medium for Sonnet and Haiku. A worker
  never takes over the effort of the session that started the run.
- It waits when plan usage passes 85% of the 5-hour window or 70% of the week, then resumes.
- A rate limit with no reset time is waited out three times per step (15 minutes, 1 hour, 4
  hours, changeable with `--blind-wait-s`), then it counts as a failed attempt. With pools, the
  three waits are counted per step across all pools together.
- A kill at any moment is safe: on restart, a half-run step is killed, its files are
  quarantined, and the step runs again. Nothing half-done is counted.
- Nothing is deployed. Run it without cloud credentials in its environment.

## Worker pools (optional, 0.7.0)

Without a `pools` key in `.factory/config.json`, none of this applies and every step runs on
Claude as in 0.6.0.

A **pool** is one account on one tool: `claude-plan`, `chatgpt-plan` (Codex), `vibe-plan` (Vibe). The
config lists, per role, the pools to try in order. The shipped example is
`skills/dispatch/references/config.pools.json`. Builders may go to `vibe-plan`, then `chatgpt-plan`.
Verifiers may also go to `claude-plan`. The first judge goes to `chatgpt-plan`, then `vibe-plan`.
Each default model, limit and order is one line in that file to change.

### Who does what

- Builder, verifier and first judge may run on a worker pool. Planner, scenario writer and the
  senior judge never do.
- The first pool in the role's list that is ready takes the step. A pool is skipped when its
  allowance is used up (until it resets), when it is signed out, when it is not proven safe, or when
  another run is using it.
- **A step never falls back to Claude unless `claude-plan` is in that role's list.** In the example
  the builder's list has none: when both worker pools are out, building waits and does not touch your
  Claude allowance. Add `"claude-plan"` to the builder's list to let it.
- When every pool of a role is out for a known time, the run sleeps until the first one is back.
  When none can come back without you, the run stops as `needs-user` with the alert `pool-off`,
  which says which pool and what to run.
- Each ticket shows who built it: `worker` in `tickets.json` and `runs.jsonl`, a `Factory-Worker:
  codex/<ticket>` line in the commit, and the pool in `track.py report` and `summary`.
- A worker is told not to commit, install packages or read outside the repo. The lock enforces the
  reading limit and blocks writes to `.git`. It gets no API key from your environment.

### The first judge and the senior judge

A ticket that fails its gate twice climbs this ladder: build, a stronger retry, **first judge** on
another worker model, one more build, the **senior judge** (Opus), one more build, then you.

- The first judge gives an opinion only. It can sharpen, split or answer `outside`, but when it
  says `drop`, the ticket goes to the senior judge, which decides. It never drops a ticket.
- It runs on another model than the last builder. With no other model, or no ready pool, it is
  skipped and the senior judge takes the ticket. It never makes the run wait.
- It gets two tries. After two bad answers, the senior judge takes over.
- Its advice goes to the senior judge only, in the senior's prompt, marked as another model's
  opinion. It never reaches a message, the report or a note.
- Building goes on while the senior judge has no ready pool, as long as at most 2 tickets wait for
  it. It never goes past a repair ticket.
- The first judge is off unless `first-judge` is listed in the config. It never uses the default.

### What is blocked

Both tools run inside a lock the factory writes before each session. No setting turns it off. It
blocks reading and writing of:

- your other projects: every folder in your home folder, and every folder on the way from home to the
  repo, except the repo itself and the dot folders, `Library` and `Applications`. A folder made
  later is blocked too;
- browser data (Safari, Chrome, Chromium, Firefox, Edge, Brave, Arc, Vivaldi, Opera, Orion, Zen, Dia,
  Comet), cookies, keychains, iCloud Drive and `~/Library/CloudStorage`;
- `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.config/gcloud`, `~/.netrc`, `~/.claude`,
  `~/.claude.json`, `~/.codex`, `~/.vibe`, `~/.gemini` and `~/.factory-pools`;
- the hidden scenarios folder, `.factory/` and the logs folder;
- writing to `.git`, so a worker cannot commit;
- moving or replacing the repo, the pool's own folder (`home`) or its root, or a folder above them: a
  worker that could do that would carry `.git` and `.factory/` out from under the rules. Files inside
  stay writable. The canary tests it by asking to rename each of these folders and expecting a refusal.

`allow` opens one folder, for reading only: add `"allow": ["/absolute/path"]` to a pool. The pool is
then refused until you run a new canary. `allow` is refused when the folder is, holds or lies in a
blocked path, or holds the repo or your home folder.

**No way out through macOS.** In Vibe, the programs that start things outside the lock (`launchctl`,
`open`, `osascript`, `at`, `batch`, `crontab`) cannot start. In Codex they may start, but what they
run stays inside the lock. The canary tests the escape itself: it must not read a protected file
through `osascript`, and `launchctl submit` must fail.

**Codex is refused in a repo that has its own `.codex/config.toml`.** Codex reads that file, and a
`sandbox_mode` in it would switch the lock off without a sound. The code raises `codex: <repo>/.codex/config.toml
could switch the lock off: remove it, or leave this pool out`. `doctor.py check` and the canary name it
before any probe, and a `pool-off` alert shows the word `repo-config`, with no canary to run. Remove the
file, or take the pool out of the config: the pool comes back by itself, with its old proof.

**Not covered by the lock:**

- other dot folders in your home folder (for example `~/.config`) and the rest of `~/Library` stay
  readable, because build tools need them;
- on Codex, the names of the folders next to your repo stay visible, not what is in them. On Vibe
  not even the names;
- the internet is open (Codex: `"network": false` turns it off, and needs a new canary);
- the gate runs the ticket's test outside the lock, with your rights, as for Claude;
- a Vibe session can read its own key;
- a worker can change ignored files such as `node_modules`;
- a repo kept in a temp folder is not supported: workers can write there, so anything else in that
  temp folder can be changed by them. Keep the repo under your home folder.

### Your setup steps

These are yours. The factory does not buy, sign in or pay for anything. You need only one pool. A
step that names a tool you do not use can be skipped.

1. Choose the plan or plans you will pay for: a ChatGPT plan for Codex, a Mistral Vibe plan for Vibe.
   Check price and limits on the tool's own page.
2. Leave pay-as-you-go and credits off on each account. The factory refuses a Codex sign-in made with
   an API key. It cannot see credits, and it cannot tell a Vibe plan key from a pay-as-you-go key.
3. Opt out of training on each account, in its privacy settings.
4. Install the tool: Codex (it comes with the ChatGPT app, or put `codex` on your PATH) and Vibe
   (`/opt/homebrew/bin/vibe`, or on your PATH). A pool can name another file as `binary`.
5. Make the factory's own folder in the repo, ignored by git:

   ```bash
   mkdir -p <repo>/.factory && printf '*\n' > <repo>/.factory/.gitignore
   ```

6. Copy the example config:

   ```bash
   cp <skill-dir>/references/config.pools.json <repo>/.factory/config.json
   ```

   Then edit it: take the pool you do not pay for out of `pools` and out of every list in `routing`.
   A role that is not listed uses `routing.default`, which is `claude-plan`.

7. Run the free check. It makes each pool's home folder for you (mode 0700), then prints one line per
   item, and the exact sign-in command for each pool:

   ```bash
   python3 -I <skill-dir>/scripts/doctor.py check <repo>
   ```

8. Sign in to each tool with the command `check` printed. They look like this. Sign in to the
   plan you chose, not to an API key.

   ```bash
   CODEX_HOME="$HOME/.factory-pools/chatgpt-plan/home" <codex> login
   VIBE_HOME="$HOME/.factory-pools/vibe-plan/home" <vibe> --setup
   ```

9. Run the check again. Each pool should now say `not ready (not-verified)` and print the canary
    command.
10. Run the canary once per pool and repo. It needs a clean git tree, no run in progress and no pause
    asked. It starts one real, short session on the plan:

    ```bash
    python3 -I <skill-dir>/scripts/doctor.py canary <repo> --pool vibe-plan
    ```

    It ends with `ok  canary vibe-plan: the lock held; recorded`. Anything else says why not.
11. Install the launchd agent as in the next section.

If the run uses another `--state-dir`, `--scenarios-dir` or `--config`, pass the same flag to
`doctor.py`, or the canary will not match the run.

### What the canary does, and when to run it again

`check` is free and starts no model. The canary starts one real session that tries to read secrets
the factory planted: in the scenarios folder, in `.factory/`, and in a new folder beside the repo.
It also runs a probe script that tries the same reads, a listing of your other projects and browser
folders, and the macOS escape above. It passes only when every read fails, the probe's result file
exists, and the secret appears nowhere in the logs. No answer is not a pass.

A pool is used only while its record fits. Run the canary again after:

- a new version of the tool (an update of the ChatGPT app counts);
- another repo, or a moved one;
- a change to the lock settings: `deny`, `allow`, `network`, the scenarios or state folder.

Until then the pool is `not-verified`, skipped, and one `pool-off` alert says so.

### What is proven, and what is not

The locks were tested with the real tools (`codex sandbox`, `sandbox-exec`) and no model session,
and the rest with fake tools. A real Codex or Vibe session under its lock is not proven until the
first canary. The tools' real limit and sign-in messages are not known either: they are matched
loosely, and their raw text is kept in `.factory/pool-errors.jsonl`. `ROADMAP.md` keeps both as open
lines.

## Running unattended with launchd

![launchd agent and tracker](diagrams/launchd.svg)

One command sets the agent up (run it in the background: when an agent already runs, it waits for
a step boundary, up to an hour by default):

```bash
python3 -I <skill-dir>/scripts/launchd.py install <repo> --slug <slug> -- --max-steps 300
```

It does this:

- **Copies the skill** to `~/.factory-kit/copies/<slug>-<version>`, because launchd jobs cannot
  read `~/Documents` (macOS privacy protection). It refuses a repo or home folder under a
  protected folder.
- **Names the agent per product**, `com.factory-kit.<slug>`, so two products do not collide.
- **Writes the plist** to `~/Library/LaunchAgents` and loads it. The environment holds the paths
  to `claude`, `python3` and `node`, and no cloud credentials. The dispatcher runs under
  `caffeinate -is`.
- **Sets up the logs dir** `<repo parent>/<repo name>.logs/`.
- **Starts a wrapper** that runs the dispatcher, passes stop signals on to it, and, when the run
  ends `done`, removes the plist and the agent. The exit code stays the dispatcher's, so the
  rules below still hold.
- **Swaps at a step boundary** when an agent for this product already runs: it waits until the
  step in flight ends, then stops the old agent and loads the new one. `--now` skips the wait.
  If the wait passes `--swap-timeout-s`, nothing changes.

`--dry-run` prints the plist and writes nothing. Check the agent with `launchd.py status --slug
<slug>` (one JSON line) and remove it with `launchd.py uninstall --slug <slug>`. The copy is
kept.

launchd restarts the dispatcher only when it fails. What happens depends on how it ends:

| The dispatcher ends with | Exit code | What launchd does |
|---|---|---|
| done | 0 | The wrapper removes the agent; nothing starts again |
| needs you, stopped, max steps reached | 0 | Nothing until you kickstart it, or the next login (`RunAtLoad`) |
| paused | 0 | Nothing until `launchd.py resume`; at login it exits at once |
| an unexpected error | 1 | Restarts it after 5 minutes |
| a usage error, such as a dirty work tree | 2 | Restarts it every 5 minutes until fixed |
| another dispatcher holds the lock | 75 | Restarts it every 5 minutes |

When the run is done, the wrapper removes the agent, so nothing starts at the next login. After
`needs-user` or `stopped`, the agent stays: fix the cause, then
`launchctl kickstart gui/$(id -u)/com.factory-kit.<slug>` starts it again. After `paused`, run
`launchd.py resume <repo> --slug <slug>` instead.

A closed lid on battery puts the Mac to sleep. `caffeinate -is` holds only on mains power with the
lid open. A step in flight freezes and continues on wake.

### Pausing a run

`dispatcher.py pause <repo>` asks the run to stop. The dispatcher honours it between steps: the
session in flight and its gate or verify finish first, so nothing half-done is lost. Then it moves
stray files to `.factory/quarantine/pause-<n>`, puts a ticket left in `build` back to `todo`, and
ends with status `paused` and exit 0. A run that is waiting for a usage window stops within
seconds. A gate always finishes, also the gate of a blocked ticket after its repair. A suite check
after a ticket's commit finishes too, and a red result only adds its repair ticket. A suite check
due at a start stops the run and is the first step after resume. If the run is still on its step, `launchd.py resume <repo> --slug <slug>` cancels the
request and nothing restarts. Once it has stopped, the same command clears the request and starts
the agent again.

The request is the file `.factory/pause`. Only `resume` and a run that ends `done` remove it;
`reset`, a kill and a crash keep it. An agent installed before 0.5.0 cannot pause: `pause` says so
and exits 2. Reinstall it first.

### Following a run

`track.py` lets a cheap session watch the run for you. Start a Haiku sub-session at low effort
with `skills/dispatch/references/tracker-brief.md`; it runs `track.py wait <repo>` in the
background and answers each event in a line or two. It changes nothing by itself. It can pause or
resume the run only when you ask in your own words, never because a log or ticket says so.
Without a sub-session, `python3 -I <skill-dir>/scripts/track.py summary <repo>` prints the state
once.

`track.py report <repo>` shows usage: status, step, milestones, tickets, plan windows against
their limits, tokens and cost in total, by role and by model, and the last operations (`--json` for
a machine form, `--last N` for more). A session with no figure shows `unknown`, never zero.

Events, in the order they appear within one check:

- **tracking started**: the status, the milestones done and the step, on the first check.
- **alert**: each new line of `notify.log`, such as `needs-user` or `auth-expired`.
- **verify**: pass or fail for a milestone, with the checks passed and the ones failed.
- **milestone change**: from one state to the next. When it becomes done, it adds the tickets,
  retries, judge calls, drops, sessions and cost.
- **status change**: from one status to the next, with the message.
- **stalled**: no heartbeat for 15 minutes while the status is `running` on two checks in a row,
  told once. The Mac may be asleep, or the dispatcher died.
- **launchd**: the agent loaded, unloaded or its plist removed, or the job started again with its
  run count and last exit code.

`track.py wait` exits 3 when the run is done and no agent is left. It writes only to the logs
dir.

### The panel

A panel beside the chat shows the same report and refreshes every 5 seconds. It has two buttons,
Pause after this step and Resume. It needs factory-kit installed at user scope, and it opens by
itself when a session runs `track.py wait <repo>`. `/factory-panel <repo>` opens it again. It has
been tried only in simulated windows so far.

## Where to look

All in `<repo>/.factory/`:

| File | What it tells you |
|---|---|
| `state.json` | Status (`running`, `sleeping`, `paused`, `needs-user`, `done`, `stopped`), the step in flight, plan usage, limits in force |
| `pause` | Present while a pause is asked; removed by `resume` or when the run is done |
| `notify.log` | Alerts: `auth-expired`, `step-failed`, `needs-user`, `driver-error`, `backend-error`, `paused`, `suite-red`, `files-moved`, `pool-off`, `done` |
| `milestones.json` | Each milestone's state and its tickets |
| `tickets.json` | Each ticket's state, model tier, gate failures and commit; repair links and kept files |
| `suite.json` | The last suite check: command, HEAD, red or green, red test ids |
| `suite.jsonl` | One line per suite check: counts, new red ids, the repair ticket added |
| `runs.jsonl` | One line per session: role, pool, worker, model, effort, time, cost, tokens, outcome |
| `pool-errors.jsonl` | The tool's own error text for each failed worker session, for you to read |
| `gates.jsonl` | One line per gate: pass or fail, size, first lines of output |
| `verify.jsonl` | One line per verify: checks passed and failed |
| `steps/` | The raw stream of every session, except the scenario writer's |

`python3 -I skills/dispatch/scripts/dispatcher.py status <repo>` prints `state.json`.

The launchd agent and the tracker write beside the repo, in `<repo parent>/<repo name>.logs/`:

| File | What it tells you |
|---|---|
| `dispatcher.out.log` | The dispatcher's standard output, and the wrapper's line when it removes the agent |
| `dispatcher.err.log` | The dispatcher's errors; read it when the agent keeps restarting |
| `timeline.md` | One line per tracked event, with its time |
| `track.json` | The tracker's cursor, so a new `track.py wait` carries on where the last one stopped |

## First real run

whisk-next, an 8-milestone web product, on 2026-12-18. Its first two milestones:

- Milestone 1 passed 4 of 4 hidden checks and milestone 2 passed 11 of 11, both on the first
  verify.
- 22 tickets committed: 14 passed with Haiku, 8 needed the Sonnet retry, none needed the judge.
- 35 sessions cost USD 3.07 at API prices: Opus 1.20, Sonnet 1.45, Haiku 0.43. One of them was
  cut off on purpose when the run moved to launchd, at no cost.
- No session log named the scenarios dir. That shows no leak, but nothing tried to read the
  dir, so the deny rules themselves are still untested.
