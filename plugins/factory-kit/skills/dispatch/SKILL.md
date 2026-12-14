---
name: dispatch
description: Start, read or reset the factory-kit dispatcher that runs a campaign-kit campaign one fresh headless session per step, waits when plan usage is high, and survives kills and restarts. Use when a campaign must run unattended or stopped halfway.
argument-hint: run|status|reset <repo> [--slug <slug>]
effort: low
---

# dispatch

Claude Code stays the assistant in charge. Through this skill it starts, reads (`status`) and resets the dispatcher. The script is a plain loop with no LLM: it keeps the heartbeat and runs each step in a fresh session. `<skill-dir>` below is this skill's folder.

## Commands

```
python3 -I <skill-dir>/scripts/dispatcher.py run <repo> --slug <slug> [--claude PATH] [--state-dir DIR] [--config FILE]
    [--campaign-plugin DIR] [--five-hour-max F] [--weekly-max F] [--limit-wait-ms N] [--reset-slack-s 60]
    [--step-timeout-s 1800] [--limit-grace-s 120] [--max-budget-usd N] [--max-failures 3]
    [--heartbeat-s 30] [--max-steps 50]
python3 -I <skill-dir>/scripts/dispatcher.py status <repo> [--state-dir DIR]   # prints state.json
python3 -I <skill-dir>/scripts/dispatcher.py reset <repo> [--state-dir DIR]    # clears failures, status -> "stopped"
```

Phase 1's allowed tools are the textkit fixture's: do not point the dispatcher at a real repo, because its steps cannot run the tools they need and each failed session burns usage.

Run it in the background (it can sleep for hours) and read `status` to report. From the marketplace cache, pass `--campaign-plugin` with the installed campaign-kit folder.

Exit codes: 0 done, needs the user, or stopped by SIGTERM/SIGINT; 1 unexpected error; 2 usage or config error; 75 another dispatcher holds the lock.

## config.json

Default `<state-dir>/config.json`, written on first run:

```json
{"version": 1,
 "routing": {"default": "claude", "steps": {}},
 "backends": {"claude": {"limits": {"five_hour": 0.85, "seven_day": 0.70}, "limit_wait_ms": 60000}}}
```

In phase 1 every step goes to `claude`. A route to `codex` is a stub: it notifies `backend-error` ("not implemented in phase 1") and spawns nothing. A backend waits when a window reaches its limit (fraction of the allowance) until that window resets.

## State files

State dir: `<repo>/.factory/` (holds a `.gitignore` of `*`).

- `lock`: one dispatcher per state dir.
- `state.json`: status (`running`, `sleeping`, `needs-user`, `done`, `stopped`), the current step, `last_beat`, `sleep_until`, usage, failures, completed keys, one message line. A `step` still set at startup means the last run did not finish cleanly: it is killed, quarantined and re-run.
- `notify.log` (also on stderr): `<utc> factory <slug>: <kind> — <text>`, with kind one of `auth-expired`, `step-failed`, `needs-user`, `driver-error`, `backend-error`, `done`.
- `runs.jsonl`: one line per session (key, attempt, exit, killed, clean, cost, outcome).
- `steps/`: raw stream and stderr per session; `quarantine/<seq>/`: files an unclean step wrote.

On `auth-expired`, run `claude setup-token` once for a long-lived login, then start again. On `step-failed` (3 failures), look at the step log, fix the cause, then `reset` and `run`.

## launchd

Template: `<skill-dir>/references/com.factory-kit.dispatcher.plist`. Copy it to `~/Library/LaunchAgents/`, replace `__PYTHON__ __DISPATCHER__ __REPO__ __SLUG__ __CLAUDE__ __LOG_DIR__ __PATH__`, then:

```
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.factory-kit.dispatcher.plist
launchctl kickstart gui/$(id -u)/com.factory-kit.dispatcher
```

`caffeinate -is` keeps the Mac awake on mains power. Closing the lid still stops work. launchd restarts the dispatcher after a failure (not after a clean exit), at most every 300 s.

## Manual end-to-end run

`python3 -I <skill-dir>/scripts/e2e_textkit.py --confirm-spend` runs the textkit fixture with the real `claude` (about USD 1). Without the flag it only prints the plan and exits 2.
