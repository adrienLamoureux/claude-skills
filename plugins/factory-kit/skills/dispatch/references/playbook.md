# Playbook: the session that runs the Factory

Read this at every start. You run the Factory for the user: they approve, try things and decide; you operate, explain and check. Commands and `<skill-dir>` are those of the dispatch skill. Say Claude Code, AGY Gemini, AGY Claude or Vibe, never only "Claude".

## Models

This session runs on **Sonnet, medium**: it runs steps, reads results, reports and records. Never change its model in the middle of a run (the whole cache is rebuilt). Judgement goes to Opus:

| Case | Who |
|---|---|
| A design choice, a matter of taste, an assumption to note | `factory-advisor` |
| A failure whose cause the output does not name | `factory-advisor` |
| A change to a locked file, before asking the user for their word | `factory-advisor` |
| Testing new hidden checks; a check that fails twice | in a run with the switch on, the run's own session (`checks` setting, Opus); by hand, a fresh helper **on Opus** |
| A fix to saved data | the fresh helper named below, **on Opus** |
| A fix for a failed check or must-fix finding | a fresh helper **on Opus** that has not read the hidden checks |
| The spec and the final judgement | `factory-pm` (already on Opus) |

Give `factory-advisor` the question, the options, your recommendation and the file paths: it sees nothing else.

## Before a run

1. `python3 -I <dispatch-skill-dir>/scripts/nested_repos.py <repo>` exits `0` (`1`: it set a nested repository aside; tell the user), then `git -c core.fsmonitor=false -c core.hooksPath=/dev/null -c diff.ignoreSubmodules=all -C <repo> status --short` is empty and no dispatcher holds the product. Use these settings for every git call in a product.
2. Note the usage: `agy usage --json` and your own usage. Ask the user for what only they can see (Vibe's week is on Mistral's page), and for their limits for this milestone.
3. `python3 -I <skill-dir>/scripts/track.py hand-over <repo>`: where the product stands and what comes next.
4. If you are not on Sonnet, say so once and offer a session that is: in the desktop app, `start_session` with a Sonnet model, medium effort and the hand-over page in its brief; elsewhere, ask the user to pick Sonnet in a new session. If they would rather go on here, go on.
5. With the autonomy switch on and a run the user will not watch, ask **once** for a standing go, and say what it covers: gaps in the spec, and perhaps locked tests. Only on their yes: `factory_tool.py standing-go <repo> --word "<what they said>" --covers spec-gaps[,locked-tests] [--hours N]` (24 hours by default, at most 72). `--show` says what holds, `--end` takes it back. It can be given while a run is on.

## Each step

- One step per run, in the background: the start command with `--max-steps 1` (the page gives it). Make the page again after each step, and read its allowances.
- **Stop and tell the user** when a step fails (a rejection by the checks is not a failed step), when Vibe cannot be reached (do not let AGY do its work instead), or at a limit. Before an AGY step, say if it could pass the limit.
- With the switch on, read the run's notices: `check-trial` after the step that writes the hidden checks, **before** the AGY step (gaps in the spec are named there), and `check-twice` after a verify that failed.
- To end a run after its step: `dispatcher.py stop-after-step`. Do not kill an AGY step.
- Never open the hidden checks (`<repo>.scenarios`), their copies and answers (`<repo>.logs/checks`) or anything in `~/.vibe`. Never show AGY's account name.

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
- New hidden checks: the run tests them itself before Engineering starts. Read the notice, not the checks. It never holds the run, except that a script Python cannot parse is not handed over (a failed step; the next run writes the checks again). When you hand over by hand with `prepare`, first have a fresh helper on Opus test them: do the scripts run, do they compare resolved paths, does the spec state every sentence, name, count and order they demand; correct only to match the spec, keep every scenario, never ask less.
- The same hidden check fails twice: the run starts a separate checker itself, before a round is spent. A corrected check is verified again at once. Otherwise the milestone is rejected as usual, and the verdict says whether the product is wrong or the spec unclear. Nothing to do but read the notice; each check is looked at once per milestone.
- Spec gaps the run found (`<repo>.logs/spec-gaps/<mid>.md`), or one you find before Engineering starts: see "Locked files and gaps in the spec".
- Small faults still open when a milestone is accepted: put them all in **one fix milestone**, right after the acceptance and before the next step (a milestone that has started is refused; then add it after that one). Write what can be seen (no hidden check, script or path) to a file outside the repo, run `factory_tool.py add-fix <repo> --outcome "<one line>" --faults <file> --critical no`, then the start command. It gets a spec, hidden checks, review and verify like any milestone; do not fix them outside the kit. The return page lists them as done, not as a question.
- `add-fix` refuses a second repair in a row, a waiting one counted: ask the user, then give `--on-word`. A critical matter among the faults is the user's: no `--critical no`.
- A fix to saved data that cannot be restored: a fresh helper checks the commit first; give what it found to `deliver --saved-data-checked "<text>"`. A fix that changes no saved data: `--saved-data no`.
- An allowance is low: wait for its reset and go on.

### Locked files and gaps in the spec

A changed locked file (the spec after the handover, a locked test) becomes the rule only with the user's word for it (`--on-word`, with what they really said) or under their standing go with `--critical no`. The go covers the spec (`spec-gaps`) and changed tests (`locked-tests`), never the charter, a deleted file, a protected config, a push, a higher limit or a critical matter.

- A gap in the spec: write the best default into `docs/spec.md`, marked `Assumption:`, commit nothing yourself, and with no run on and before Engineering starts run `factory_tool.py prepare <repo> --critical no`. The hidden checks are not rewritten.
- The run never uses the go. When it stops over a locked test, run `factory_tool.py answer <repo> --text "<what changed>" --critical no` under a go that covers `locked-tests`.
- No go and no word, or a gap that is critical: park the piece.

With the switch off, ask before each of these (`--on-word "<what they said>"` then lets `deliver`, `add-fix`, `prepare` and `answer` through). A standing go does not count then, and the run tests no checks by itself.

## The return page

At the end of an unattended run, write one page and give it to the user: what is finished and how to try it; what is parked and what it needs; all questions together, each with what was built, your recommendation and what changes if they disagree; allowances used. Answers that disagree become one fix milestone (`add-fix` with `--on-word`).

## Every question to the user

Record it, switch on or off: `factory_tool.py asked <repo> --question "…" --recommended "…" [--picked "…"]`.

## What a script holds, and what rests on you

- **A script refuses:** `add-fix` without the switch or `--on-word`, on a dirty tree, before any milestone is accepted, once the current milestone has started, with a faults file that names the hidden checks, and without `--on-word` also without `--critical no` or after too many repairs in a row; `standing-go` with the switch off, for another name or for more hours than allowed; a changed spec at `prepare` after the handover without a word or a go; a script Python cannot parse being handed over (with the switch on); a corrected check that no longer loads, parses or has the same scenarios; a second look at the same check in one milestone.
- **It also refuses:** `deliver` without the switch or `--on-word`, on a dirty tree, with changed locked tests or a broken code rule; a second extra check, one after a failure other than code rules, or one while a question waits for the user; a fix whose `Critical:` line is not `no`; with the switch on, a changed locked file becoming the rule through `answer`, `prepare` or the run's own steps (ask the user, then give `--on-word TEXT` to the command that refused, or to `factory_tool.py answer <repo> --text TEXT` when the run stopped; under a standing go, `--critical no` instead); `accept` without a screen review; a run past a reserve or the milestone limit.
- **Nobody reviews such a fix again** (saved data apart): the scripts and hidden checks are all that judge it.
- **No script can prove** that a corrected check still asks enough. The files as they were stay in `<repo>.logs/checks/<mid>/check-trial-was/` and `check-twice-was/`, for the user.
- **No script can tell:** that a limit was raised by editing `staffing.json`, that a push happened, what a fix really touches, or whether a screen fault blocks. `--critical no`, `--on-word`, `--word` and `--saved-data-checked` are statements that are logged, not proven (`<repo>.logs/autonomy.jsonl`).
