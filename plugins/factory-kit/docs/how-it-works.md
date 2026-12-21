# How `factory-kit` 1.0 works

`factory-kit` 1.0 unifies the autonomous outer loop (`dispatcher.py`, `launchd.py`, `pause.py`, `track.py`, `report.py`, and the live Run Panel) with the black-box Client ↔ Engineering Orchestrator `.handoff/` protocol.

## Lifecycle

1. **Human approves `docs/charter.md`** via `/factory-kit:charter <idea>`.
2. **`dispatcher.py run <repo>`** advances each milestone autonomously:
   - `spec`: `Claude Code` (Opus, high) writes behavioral requirements (`R1..Rn`).
   - `scenarios`: `Claude Code` (Sonnet, medium) writes hidden acceptance scripts into `<repo>.scenarios/<mid>/`.
   - `ready-for-engineering` / `rejected`: invokes the external Engineering Orchestrator (`agy`) as a single opaque call (in `headless` mode) or pauses with the brief path (in `interactive` mode).
   - `delivered`: runs tamper checks, `package.json`/`app.json` guards, quality ratchets, full test suite, and hidden scenarios. Accepts and advances automatically on pass, or rejects with observable-only feedback on fail.
3. **Human wakes up only for** `needs-user`, `step-failed`, `quota-paused` (optional), or `done`.
