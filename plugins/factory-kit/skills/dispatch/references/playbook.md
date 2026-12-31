# Playbook: the session that runs the Factory

Read this at every start. You run the Factory for the user: they approve, try things and decide; you operate, explain and check. Commands and `<skill-dir>` are those of the dispatch skill. Say Claude Code, AGY Gemini, AGY Claude or Vibe, never only "Claude".

## Models

This session runs on **Sonnet, medium**: it runs steps, reads results, reports and records. Never change its model in the middle of a run (the whole cache is rebuilt). Judgement goes to Opus:

| Case | Who |
|---|---|
| A design choice, a matter of taste, an assumption to note | `factory-advisor` |
| A failure whose cause the output does not name | `factory-advisor` |
| A change to a locked file, before asking the user for their word | `factory-advisor` |
| Testing new hidden checks; a check that fails twice; a fix to saved data | the fresh helper named below, **on Opus** |
| A fix for a failed check or must-fix finding | a fresh helper **on Opus** that has not read the hidden checks |
| The spec and the final judgement | `factory-pm` (already on Opus) |

Give `factory-advisor` the question, the options, your recommendation and the file paths: it sees nothing else.

## Before a run

1. `git -C <repo> status --short` is empty and no dispatcher holds the product.
2. Note the usage: `agy usage --json` and your own usage. Ask the user for what only they can see (Vibe's week is on Mistral's page), and for their limits for this milestone.
3. `python3 -I <skill-dir>/scripts/track.py hand-over <repo>`: where the product stands and what comes next.
4. If you are not on Sonnet, say so once and offer a session that is: in the desktop app, `start_session` with a Sonnet model, medium effort and the hand-over page in its brief; elsewhere, ask the user to pick Sonnet in a new session. If they would rather go on here, go on.

## Each step

- One step per run, in the background: the start command with `--max-steps 1` (the page gives it). Make the page again after each step, and read its allowances.
- **Stop and tell the user** when a step fails (a rejection by the checks is not a failed step), when Vibe cannot be reached (do not let AGY do its work instead), or at a limit. Before an AGY step, say if it could pass the limit.
- To end a run after its step: `dispatcher.py stop-after-step`. Do not kill an AGY step.
- Never open the hidden checks (`<repo>.scenarios`) or anything in `~/.vibe`. Never show AGY's account name.

## Autonomy switch on: work alone as long as possible

The user is like a CEO who is often away. **If it can be undone and stays on this machine, decide, log it and go on.** Never stop on a question while work remains that does not depend on it.

**Heal what you can yourself.** A known fault with a clear fix is work, not a question, also after a milestone is accepted. A kit that has no path for it is a technical matter: take the smallest route that can be undone and keeps an independent check, log it, and list the gap for the next kit release. Never edit the kit's own records by hand.

| The question is about | Do |
|---|---|
| Technical matters: causes, faulty checks, retries, cut-off steps, who fixes | Decide and go on |
| Functionality or taste | Take the best default that fits the charter, note it as an assumption, go on, ask at the end |
| Critical matters (sign-in, personal data, money, saved data that cannot be restored), hosted resources (a push, a service, a higher allowance limit), restrictions of the machine (a permission, a missing sign-in) | Park that piece, go on with what does not depend on it |

The set allowance limits always hold. At most one milestone is built on an unanswered question. A milestone that fails its last round is parked with its cause.

How the routine steps are done:

- A delivery that was finished but cut off: `factory_tool.py deliver`. It needs a round in which the contractor worked.
- Failed checks and must-fix findings: a helper on Opus fixes them, in commits of their own that the user can undo, then `deliver`. A session or helper that has read a hidden check writes no fix for it.
- One extra check after the last round, when the only fault is a code rule broken by such a small fix and no question waits for the user: `deliver`.
- A screen review (step 3 of the `verify` skill) with no blocking fault: `screen-review --pass "<line>" --smaller <file>` lists the small faults. Then start the run again.
- New hidden checks: before Engineering starts, a fresh Claude Code helper tests them against the spec (do their scripts run, do they compare resolved paths, does the spec say every sentence, name and count they demand).
- The same hidden check fails twice: before the next round, a fresh helper that may read it finds the cause and names who is wrong: the product, the spec or the check. It reports without the check's contents. It may correct a check to match the spec, never to ask less than the spec, after a backup.
- Small faults still open when a milestone is accepted: fix them at once, within the allowance limits. A helper on Opus fixes them in commits of their own; then all tests, a fresh reviewer and a look at the changed screens. The return page lists them as done, not as a question.
- A fix to saved data that cannot be restored: a fresh helper checks the commit first; give what it found to `deliver --saved-data-checked "<text>"`. A fix that changes no saved data: `--saved-data no`.
- An allowance is low: wait for its reset and go on.

**Locked files** (the spec, locked tests) still need `--on-word` with what the user really said. Ask for that word once, with the go for an unattended run ("you may close gaps in the spec"). Without it, park the piece.

With the switch off, ask before each of these (`--on-word "<what they said>"` then lets `deliver` through).

## The return page

At the end of an unattended run, write one page and give it to the user: what is finished and how to try it; what is parked and what it needs; all questions together, each with what was built, your recommendation and what changes if they disagree; allowances used. Answers that disagree become one fix milestone.

## Every question to the user

Record it, switch on or off: `factory_tool.py asked <repo> --question "…" --recommended "…" [--picked "…"]`.

## What a script holds, and what rests on you

- **A script refuses:** `deliver` without the switch or `--on-word`, on a dirty tree, with changed locked tests or a broken code rule; a second extra check, one after a failure other than code rules, or one while a question waits for the user; a fix whose `Critical:` line is not `no`; with the switch on, a changed locked file becoming the rule through `answer`, `prepare` or the run's own steps (ask the user, then give `--on-word TEXT` to the command that refused, or to `factory_tool.py answer <repo> --text TEXT` when the run stopped); `accept` without a screen review; a run past a reserve or the milestone limit.
- **Nobody reviews such a fix again** (saved data apart): the scripts and hidden checks are all that judge it.
- **No script can tell:** that a limit was raised by editing `staffing.json`, that a push happened, what a fix really touches, whether a screen fault blocks, or whether what you give `--on-word` and `--saved-data-checked` is true. Both are statements that are logged, not proven (`<repo>.logs/autonomy.jsonl`).
