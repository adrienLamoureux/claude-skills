---
name: dispatch
description: "Start, read, pause, resume, or reset the factory-kit 1.0 autonomous loop that coordinates Client specs/scenarios/verification with the external Engineering Orchestrator via .handoff/, supports launchd, tracking, and a live run panel. Use when an approved charter must run unattended, be paused, or stopped halfway."
argument-hint: "run|status|reset|pause|resume <repo> [--slug <slug>] [--mode headless|interactive]"
effort: low
---

# dispatch (`factory-kit` 1.0.0)

`dispatcher.py` is a plain Python loop (no LLM in the loop itself) that runs the **Client** side of the Factory (`Claude Code`: spec, hidden black-box scenarios, verification, accept/reject) and invokes the **Engineering Orchestrator** (`agy`) as a single opaque call per round via `.handoff/`.

**Role boundary:** `Claude Code` never assumes, assigns, or supervises internal Engineering roles, models, or stages. The Engineering Orchestrator owns all architecture, design, review, decomposition, implementation, and testing decisions.

`<skill-dir>` below is this skill's folder. Protocol details: `<plugin-root>/docs/protocol.md`. Migration from pre-1.0: `<plugin-root>/docs/portage.md`.

## State Machine

```
spec -> scenarios -> ready-for-engineering -> delivered -> accepted | rejected -> needs-user
```

- **`spec`**: `claude -p` (`opus`, `high`) writes `docs/spec.md` (`R1..Rn`, purely behavioral).
- **`scenarios`**: `claude -p` (`sonnet`, `medium`) writes hidden checks in `<repo>.scenarios/<mid>/`. Commits `docs/spec.md`, snapshots tamper baseline, writes `.handoff/brief.md`.
- **`ready-for-engineering` / `rejected`**:
  - In `headless` mode (default): checks native Gemini quota via `agy usage --json`, invokes `agy -p ... --no-server --output-format json` once with credential-stripped environment (`worker_env`), and advances to `delivered` on exit `0`.
  - In `interactive` mode: stops with exit `0` and prints the handoff brief path so you can invoke `/craft` or `/remediate` in Antigravity.
- **`delivered`**: runs `factory_tool.py verify` (tamper check, `package.json`, `app.json`, quality ratchets, full test suite, hidden scenarios).
  - PASS + clean tree → regenerates `docs/map.md`, appends `.handoff/quality.csv`, commits `Factory-Accepted: <mid>`, marks `accepted`, and loops to the next milestone until all milestones are `done`.
  - FAIL → writes observable-only `.handoff/verdict.md` and rejects back to Engineering (up to `max_rounds`, then `needs-user`).

## Commands

```bash
python3 -I <skill-dir>/scripts/dispatcher.py run <repo> [--slug SLUG] [--mode headless|interactive]
    [--scenarios-dir DIR] [--claude PATH] [--agy PATH] [--agy-model MODEL] [--agy-fallback-model MODEL]
    [--agy-effort EFFORT] [--agy-settings FILE] [--worker-wrapper CMD] [--min-quota F]
    [--max-steps 40] [--step-timeout-s 1800]
python3 -I <skill-dir>/scripts/dispatcher.py status <repo>
python3 -I <skill-dir>/scripts/dispatcher.py pause <repo>
python3 -I <skill-dir>/scripts/dispatcher.py resume <repo>
python3 -I <skill-dir>/scripts/dispatcher.py reset <repo>
```

## Background (`launchd`), Tracking, and Run Panel

- `launchd.py`: `python3 -I <skill-dir>/scripts/launchd.py install|uninstall|status|resume <repo> --slug <slug>`
- `track.py`: `python3 -I <skill-dir>/scripts/track.py summary|wait|report <repo> [--json]`
- Run panel: `/factory-panel [repo]` opens automatically on `track.py wait` and talks to `pause`/`resume`.
