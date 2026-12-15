---
name: dispatch
description: Start, read or reset the factory-kit dispatcher that builds tickets one fresh headless session at a time, gates each with a script, calls a judge after two failures, waits when plan usage is high, and survives kills and restarts. Use when a ticket list must run unattended or stopped halfway.
argument-hint: run|status|reset <repo> [--slug <slug>] [--tickets FILE]
effort: low
---

# dispatch

Claude Code stays the assistant in charge. Through this skill it starts, reads (`status`) and resets the dispatcher. The script is a plain loop with no LLM: it keeps the heartbeat, moves each ticket through its states and runs each session fresh. `<skill-dir>` below is this skill's folder.

## Step machine

One ticket is in flight at a time, in file order. The ticket's state picks the next step:

```
todo -> build -> gate -> done
```

- **build**: a `builder` session writes code for the ticket (one fresh headless session).
- **gate**: scripts only, no model, no cost. Three checks every time: changed files stay inside the ticket's `owns` globs, changed lines stay within `max_lines`, and the ticket's `test` command exits 0. A pass is one commit in the product repo, with the trailer `Factory-Ticket: <id>`. After a passing gate, files outside the ticket's `owns` are restored or deleted before the commit (so a coverage or snapshot file a test writes there disappears), and test output inside `owns` is committed without a size check, so keep `owns` narrow. A fail keeps the last 40 lines of output for the next attempt and quarantines the files the attempt wrote.
- **Escalation**: a failed gate retries the build with the next, stronger model of the identity's ladder (builder: haiku, then sonnet). After the second failed gate the ticket goes to the `judge` (opus, read-only). The judge replies with one verdict: `sharpen` (new body, retry), `split` (2-4 child tickets that narrow the owned paths; the parent's full test runs again once every child is terminal) or `drop`. A judged ticket that fails the gate again goes to `needs-user`.
- States: `todo`, `build`, `gate`, `judge`, `split`, `done`, `dropped`, `needs-user`.

## Commands

```
python3 -I <skill-dir>/scripts/dispatcher.py run <repo> --slug <slug> [--tickets FILE] [--identities DIR] [--claude PATH]
    [--state-dir DIR] [--config FILE] [--five-hour-max F] [--weekly-max F] [--limit-wait-ms N]
    [--reset-slack-s 60] [--step-timeout-s N] [--gate-timeout-s 600] [--limit-grace-s 120]
    [--max-budget-usd N] [--max-failures 3] [--heartbeat-s 30] [--max-steps 50]
python3 -I <skill-dir>/scripts/dispatcher.py status <repo> [--state-dir DIR]   # prints state.json; exit 2 if there is no state
python3 -I <skill-dir>/scripts/dispatcher.py reset <repo> [--state-dir DIR]    # clears failures, reopens needs-user tickets, status -> "stopped"
```

`--tickets` seeds `<state-dir>/tickets.json` only when that file is absent. A ticket has `id`, `title`, `body`, `owns` (non-empty list of path globs), `test` (command run from the repo root) and optional `max_lines` (default 200). The repo must be a git toplevel with a clean tree. Each step's timeout is `--step-timeout-s`, else the identity's `timeout_s`; its budget is `--max-budget-usd`, else the identity's `budget_usd`.

Run it in the background (it can sleep for hours) and read `status` to report.

Exit codes: 0 done, needs the user, or stopped by SIGTERM/SIGINT; 1 unexpected error; 2 usage or config error (`factory: <message>` on stderr: no store and no `--tickets`, `<repo>` not a git toplevel, `<repo>` is the repo that holds this plugin, or a dirty tree outside a gate; also `status` with no state: `factory: no state at <path>`); 75 another dispatcher holds the lock.

## Identities

A role is one short file in `<skill-dir>/identities/`, or in the `--identities` folder: `builder.md` and `judge.md`. Each has a `# <role>` line, a fenced `json identity` block (tools, permission rules, owned paths, model ladder per backend, budget, timeout, system mode) and then the role prompt. The prompt goes into the system prompt and replaces the default one (set `"system": "append"` to append instead). The `-p` text is only the ticket: working directory, id, title, body, owned paths, test, size limit, and on a retry the last gate output. Sessions run with `--safe-mode`, strict MCP config, no slash commands, `dontAsk` permissions and only the identity's tools and rules, so a builder can edit only its owned paths and run only its test command.

## config.json

Default `<state-dir>/config.json`, written on first run:

```json
{"version": 1,
 "routing": {"default": "claude", "roles": {}},
 "backends": {"claude": {"limits": {"five_hour": 0.85, "seven_day": 0.70}, "limit_wait_ms": 60000}}}
```

Routing is by role: `routing.roles.<role>` names the backend, else `routing.default`. A route to `codex` is a stub: it notifies `backend-error` ("not implemented") and spawns nothing. A backend waits when a window reaches its limit (fraction of the allowance) until that window resets. A file with the old `routing.steps` key is rejected.

## State files

State dir: `<repo>/.factory/` (holds a `.gitignore` of `*`).

- `lock`: one dispatcher per state dir.
- `tickets.json`: the store, written atomically. Each ticket also holds `state`, `round`, `tier`, `gate_failures`, `judged`, `last_failure`, `commit`, `parent`, `note`.
- `state.json`: status (`running`, `sleeping`, `needs-user`, `done`, `stopped`), the current step (key, ticket, role, kind, backend, model, attempt), `last_beat`, `sleep_until`, usage, failures, completed keys, one message line. A `step` still set at startup means the last run did not finish cleanly: it is killed, quarantined and re-run.
- `notify.log` (also on stderr): `<utc> factory <slug>: <kind> — <text>`, with kind one of `auth-expired`, `step-failed`, `needs-user`, `driver-error`, `backend-error`, `done`. The `done` text is `<d> tickets done, <x> dropped`; `needs-user` lists `id (note)` per blocked ticket.
- `runs.jsonl`: one line per session (seq, key, ticket, role, backend, model, attempt, start, end, exit, killed, clean, cost_usd, quarantined, outcome).
- `gates.jsonl`: one line per gate (t, key, ticket, ok, size, changed, first 10 lines, commit).
- `steps/`: raw stream and stderr per session; `quarantine/`: files an unclean session or a failed gate left.

Step keys are `<ticket>:<kind>:<round>`. A commit with a `Factory-Ticket` trailer that the store has not recorded is reconciled to done at start, so a crash between commit and save loses nothing.

On `auth-expired`, run `claude setup-token` once for a long-lived login, then start again. On `step-failed` (3 failures), look at the step log, fix the cause, then `reset` and `run`. On `needs-user`, read the note, fix or reword the ticket in `tickets.json`, then `reset` and `run`.

## launchd

Template: `<skill-dir>/references/com.factory-kit.dispatcher.plist`. Copy it to `~/Library/LaunchAgents/`, replace `__PYTHON__ __DISPATCHER__ __REPO__ __SLUG__ __CLAUDE__ __LOG_DIR__ __PATH__`, then:

```
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.factory-kit.dispatcher.plist
launchctl kickstart gui/$(id -u)/com.factory-kit.dispatcher
```

`caffeinate -is` keeps the Mac awake on mains power. Closing the lid still stops work. launchd restarts the dispatcher after a failure (not after a clean exit), at most every 300 s.

## Fixture and manual end-to-end run

`<skill-dir>/fixtures/textkit/tickets.json` holds three tickets (`slugify`, `durations`, `cells`) for a small Python product. Tests build it in a temp repo and drive the dispatcher with a fake `claude`; they spend nothing.

`python3 -I <skill-dir>/scripts/e2e_textkit.py --confirm-spend` runs those tickets with the real `claude` (about USD 1). It prints the status, cost per ticket and the spec, guard and hidden scores. Without the flag it only prints the plan and exits 2.
