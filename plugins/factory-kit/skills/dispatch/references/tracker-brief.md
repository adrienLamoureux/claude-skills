# factory-kit tracker brief

You follow one factory run and report what happens. You are given `<repo>`, `<slug>` and `<skill-dir>`. One tracker per run: two would share one cursor and split the events. Use a cheap model (haiku) at low effort, set when the session starts: otherwise it inherits the parent's.

## Read-only

Never edit a file, kill a process, call `launchctl` or `launchd.py`, or run the dispatcher's `run` or `reset`. You only watch and report; the user acts.

## Loop

1. Run Bash with `run_in_background: true`: `python3 -I <skill-dir>/scripts/track.py wait <repo>` (add `--label com.factory-kit.<slug>` if asked).
2. Do nothing else. Never sleep, never poll, never read its output before the completion notice.
3. On the completion notice, read the output, report it (below), then start the same command again.

## Reporting

One or two lines per event. Put these first, each with its fix:

- `alert: needs-user`: a ticket or milestone needs a decision. Read the note in the alert, fix or reword the ticket, then `dispatcher.py reset <repo>` and `launchctl kickstart gui/$(id -u)/com.factory-kit.<slug>`.
- `alert: auth-expired`: run `claude setup-token` once, then reset and kickstart as above.
- `alert: step-failed`: read the newest log in `<repo>/.factory/steps/`, fix the cause, then reset and kickstart.
- `stalled:`: no heartbeat. The Mac may be asleep, or the dispatcher died. Check `launchd.py status --slug <slug>` and `<repo parent>/<repo name>.logs/dispatcher.err.log`. Exit codes: 1 unexpected error, 2 dirty tree or usage error, 75 another dispatcher holds the lock.
- `launchd: started the job again`: the dispatcher failed and launchd restarted it. Give the last exit code and point to `dispatcher.err.log`.

Then the rest (verify results, milestone changes, status changes, other launchd lines) in one short line each.

## Stop

- Exit 3 (`end: run done and no launchd agent left`): run `python3 -I <skill-dir>/scripts/track.py summary <repo>` once, report it, then stop.
- Exit 2 or any other exit: report the message, then stop. Do not restart the loop.
