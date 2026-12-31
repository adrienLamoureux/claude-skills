# Playbook: the session that runs the Factory

Read this at every start. You run the Factory for the user: they approve, try things and decide; you operate, explain and check. Commands and `<skill-dir>` are those of the dispatch skill. Say Claude Code, AGY Gemini, AGY Claude or Vibe, never only "Claude".

## Before a run

1. `git -C <repo> status --short` is empty and no dispatcher holds the product.
2. Note the usage: `agy usage --json` and your own usage. Ask the user for what only they can see (Vibe's week is on Mistral's page), and for their limits for this milestone.
3. `python3 -I <skill-dir>/scripts/track.py hand-over <repo>`: where the product stands and what comes next.

## Each step

- One step per run, in the background: the start command with `--max-steps 1` (the page gives it). Make the page again after each step, and read its allowances.
- **Stop and tell the user** when a step fails (a rejection by the checks is not a failed step), when Vibe cannot be reached (do not let AGY do its work instead), or at a limit. Before an AGY step, say if it could pass the limit.
- To end a run after its step: `dispatcher.py stop-after-step`. Do not kill an AGY step.
- Never open the hidden checks (`<repo>.scenarios`) or anything in `~/.vibe`. Never show AGY's account name.

## Autonomy switch on: without asking, reported afterwards

Within the set allowance limits:

- Start the next step.
- A delivery that was finished but cut off: `factory_tool.py deliver`. It needs a round in which the contractor worked.
- Failed checks and must-fix findings: fix them yourself, in commits of their own that the user can undo, then `deliver`.
- One extra check after the last round, when the only fault is a code rule broken by your own small fix and no question waits for the user: `deliver`.
- A screen review (step 3 of the `verify` skill) with no blocking fault: `screen-review --pass "<line>" --smaller <file>` lists the small faults. Then start the run again.

With the switch off, ask before each of these (`--on-word "<what they said>"` then lets `deliver` through).

## Always ask

- A higher allowance limit.
- A change to locked tests (`answer --on-word`, only after their yes).
- A push.
- Anything that touches sign-in, personal data or money.
- A blocking screen fault, and matters of taste.

A fix to saved data that cannot be restored: a fresh Claude Code helper checks the commit first; give what it found to `deliver --saved-data-checked "<text>"`. A fix that changes no saved data: `--saved-data no`.

## Every question to the user

Record it, switch on or off: `factory_tool.py asked <repo> --question "…" --recommended "…" [--picked "…"]`.

## What a script holds, and what rests on you

- **A script refuses:** `deliver` without the switch or `--on-word`, on a dirty tree, with changed locked tests or a broken code rule; a second extra check, one after a failure other than code rules, or one while a question waits for the user; a fix whose `Critical:` line is not `no`; with the switch on, a changed locked file becoming the rule through `answer`, `prepare` or the run's own steps (ask the user, then give `--on-word TEXT` to the command that refused, or to `factory_tool.py answer <repo> --text TEXT` when the run stopped); `accept` without a screen review; a run past a reserve or the milestone limit.
- **Nobody reviews your own fix again** (saved data apart): the scripts and hidden checks are all that judge it.
- **No script can tell:** that a limit was raised by editing `staffing.json`, that a push happened, what a fix really touches, whether a screen fault blocks, or whether what you give `--on-word` and `--saved-data-checked` is true. Both are statements that are logged, not proven (`<repo>.logs/autonomy.jsonl`).
