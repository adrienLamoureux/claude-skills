---
name: dispatch
description: "Start, read, pause, resume, or reset the factory-kit 1.0 autonomous loop that coordinates Client research briefs/specs/clarifications/scenarios/verification with the external Engineering Orchestrator via .handoff/, supports launchd, tracking, and a live run panel. Use when an approved charter must run unattended, be paused, or stopped halfway."
argument-hint: "run|status|reset|pause|resume <repo> [--slug <slug>] [--mode headless|interactive]"
effort: low
---

# dispatch (`factory-kit` 1.0.2)

`dispatcher.py` is a plain Python loop (no LLM in the loop itself) that runs the **Client** side of the Factory (`Claude Code`: optional research briefs, spec, clarifications, hidden black-box scenarios, verification, accept/reject) and invokes the **Engineering Orchestrator** (`agy`) as a single opaque call per round via `.handoff/`.

**Role boundary:** `Claude Code` never assumes, assigns, or supervises internal Engineering roles, models, or stages. The Engineering Orchestrator owns all architecture, design, review, decomposition, implementation, and testing decisions.

`<skill-dir>` below is this skill's folder. Protocol details: `<plugin-root>/docs/protocol.md`. Migration from pre-1.0: `<plugin-root>/docs/portage.md`.

## State Machine

```
[research -> research-done ->] spec -> scenarios -> ready-for-engineering <-> needs-clarification -> delivered -> accepted | rejected -> needs-user
```

- **`research`** *(optional)*: `agy` investigates `.handoff/research-brief.md` without editing product code, writes `.handoff/research.md`, and transitions to `research-done` (or `needs-clarification` if blocked).
- **`research-done`**: advances automatically to `spec`.
- **`spec`**: `claude -p` (`opus`, `high`) writes `docs/spec.md` (`R1..Rn`, purely behavioral; grounded in `.handoff/research.md` if present).
- **`scenarios`**: `claude -p` (`sonnet`, `medium`) writes hidden checks in `<repo>.scenarios/<mid>/` (at most 12; a refused `scenarios.json` gets one retry with the error). Commits `docs/spec.md`, snapshots tamper baseline, writes `.handoff/brief.md`.
- **`ready-for-engineering` / `rejected`**:
  - In `headless` mode (default): runs the macOS Seatbelt sandbox check (`agy_guard.py`) and canary verification gate, checks native Gemini quota via `agy usage --json` (including nested `command.data.groups[*].buckets[*]`), invokes `agy -p ... --no-server --output-format json` in unattended Turbo mode (`--dangerously-skip-permissions --mode auto`, enabled **only** when the Seatbelt sandbox or an explicit `--worker-wrapper` is active) with credential-stripped environment (`worker_env`), reloads `.handoff/milestone.json` on exit `0`, and preserves `needs-clarification` (when `.handoff/questions.md` exists) or advances to `delivered`.
  - In `interactive` mode: stops with exit `0` and prints the handoff brief path so you can invoke `/craft` or `/remediate` in Antigravity.
- **`needs-clarification`**: `claude -p` (`opus`, `high`) answers `.handoff/questions.md` into `.handoff/answers.md` (amending `docs/spec.md` if needed) **without burning a rejection round**, or escalates to `needs-user` if the answer starts with `NEEDS-USER:`.
- **`delivered`**: runs `factory_tool.py verify` (tamper check, `package.json`, `app.json`, quality ratchets, full test suite, hidden scenarios).
  - PASS + clean tree → regenerates `docs/map.md`, appends `.handoff/quality.csv`, commits `Factory-Accepted: <mid>`, marks `accepted`, and loops to the next milestone until all milestones are `done`.
  - FAIL → writes observable-only `.handoff/verdict.md` and rejects back to Engineering (up to `max_rounds`, then `needs-user`).

## What a run records and when it stops

`.factory/runs.jsonl` has one line per session:

- **Claude Code steps:** `tokens` (`input`, `output`, `cache_read`, `cache_write`) and `cost_usd`, from the `claude -p` result. The cost is Claude Code's own estimate, not a bill. A stopped or timed-out session has none.
- **Engineering steps:** `tokens` is this step's share of `agy`'s total, `tokens_total` that total for the conversation so far. Both cover the main conversation's input and output only, with no cache reads or helper agents (`tokens_scope`). `tokens` is null when an earlier total of a resumed conversation is missing, and a step that follows a failed one includes its tokens.
- **Engineering quota:** `quota_start` and `quota_end`, every window of `agy usage --json` before and after the step. Only the Gemini windows pause a run.

The dispatcher stops, writing nothing more, if the repo folder is replaced or removed, or if `.factory/record.json` is changed by anything else. So pause a run before `factory_tool.py answer`, `accept`, `reject` or `dispatcher.py reset`. `factory_tool.py init` refuses a folder whose lock a dispatcher holds.

## Commands

```bash
python3 -I <skill-dir>/scripts/factory_tool.py request-research <repo> (--brief-file FILE | --question TEXT)
python3 -I <skill-dir>/scripts/factory_tool.py answer <repo> (--answers-file FILE | --text TEXT) [--scenarios-dir DIR]
python3 -I <skill-dir>/scripts/agy_guard.py check <repo> [--scenarios-dir DIR] [--agy PATH] [--json]
python3 -I <skill-dir>/scripts/agy_guard.py canary <repo> [--scenarios-dir DIR] [--agy PATH] [--model gemini-4-hydrogen-low]
python3 -I <skill-dir>/scripts/dispatcher.py run <repo> [--slug SLUG] [--mode headless|interactive]
    [--scenarios-dir DIR] [--claude PATH] [--agy PATH] [--agy-model MODEL] [--agy-fallback-model MODEL]
    [--agy-effort EFFORT] [--agy-settings FILE] [--worker-wrapper CMD] [--no-agy-sandbox] [--skip-canary]
    [--min-quota F] [--max-steps 40] [--step-timeout-s 1800]
python3 -I <skill-dir>/scripts/dispatcher.py status <repo>
python3 -I <skill-dir>/scripts/dispatcher.py pause <repo>
python3 -I <skill-dir>/scripts/dispatcher.py resume <repo>
python3 -I <skill-dir>/scripts/dispatcher.py reset <repo>
```

## Background (`launchd`), Tracking, and Run Panel

- `launchd.py`: `python3 -I <skill-dir>/scripts/launchd.py install|uninstall|status|resume <repo> --slug <slug>`
- `track.py`: `python3 -I <skill-dir>/scripts/track.py summary|wait|report <repo> [--json]`
- Run panel: `/factory-panel [repo]` opens automatically on `track.py wait` and talks to `pause`/`resume`.
