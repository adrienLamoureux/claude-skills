# How `factory-kit` 1.0 works

`factory-kit` 1.0 unifies the autonomous outer loop (`dispatcher.py`, `launchd.py`, `pause.py`, `track.py`, `report.py`, and the live Run Panel) with the strict black-box Client ↔ Engineering Orchestrator `.handoff/` protocol.

## Architecture & Role Boundary

```mermaid
flowchart TB
    Human["Human (approves docs/charter.md, wakes on needs-user / done)"]

    subgraph Client["claude-skills — factory-kit 1.0 (Claude Code)"]
        PM["factory-pm (Opus): behavioral docs/spec.md (R1..Rn)"]
        QA["factory-qa (Sonnet): hidden checks in repo.scenarios/"]
        Loop["dispatcher.py + launchd + Run Panel"]
        Verify["factory_tool.py verify / accept / reject"]
    end

    subgraph Shared["Strict Black-Box Boundary"]
        Handoff[".handoff/ (milestone.json, brief.md, app.json, delivery.md, verdict.md)"]
        Scenarios["repo.scenarios/mid/ (outside the repo, hidden from Engineering)"]
        FactoryState[".factory/ (state.json, pause, lock — protected)"]
    end

    subgraph Eng["antigravity-skills — craft-kit 0.2 (Antigravity)"]
        Orch["AGY-Gemini Orchestrator (sole Engineering Lead)"]
        Arch["AGY-Gemini Carbon High (/architect)"]
        Rev["AGY-Claude Partner (Design Review & side review)"]
        Build["AGY-Gemini Crafters (branch factory/mid)"]
    end

    Human -->|"approve charter"| PM
    Loop -->|"status / alerts"| Human
    PM --> QA --> Scenarios
    PM --> Handoff
    Loop -->|"opaque agy invocation"| Orch
    Handoff --> Orch
    Orch --> Arch
    Orch --> Build
    Arch --> Rev
    Build --> Rev
    Build -->|"craft_check.py --mark-delivered"| Handoff
    Handoff --> Verify
    Scenarios --> Verify
```

## Milestone State Machine

```mermaid
flowchart LR
    Spec["spec (Client PM)"] --> Scenarios["scenarios (Client QA)"]
    Scenarios --> Ready["ready-for-engineering"]
    Ready -->|"opaque agy call"| Delivered["delivered"]
    Delivered -->|"verify PASS"| Accepted["accepted"]
    Delivered -->|"verify FAIL (round < max)"| Rejected["rejected"]
    Delivered -->|"verify FAIL (round == max)"| NeedsUser["needs-user"]
    Rejected -->|"opaque agy call"| Delivered
    Accepted -->|"next milestone"| Spec
```

## Lifecycle

1. **Human approves `docs/charter.md`** via `/factory-kit:charter <idea>`.
2. **`dispatcher.py run <repo>`** advances each milestone autonomously:
   - `spec`: `Claude Code` (Opus, high) writes behavioral requirements (`R1..Rn`).
   - `scenarios`: `Claude Code` (Sonnet, medium) writes at most 12 hidden acceptance scripts into `<repo>.scenarios/<mid>/`; a refused manifest is retried once.
   - `ready-for-engineering` / `rejected`: invokes the external Engineering Orchestrator (`agy`) as a single opaque call (in `headless` mode) or pauses with the brief path (in `interactive` mode).
   - `delivered`: runs tamper checks, `package.json`/`app.json` guards, quality ratchets, full test suite, and hidden scenarios. Accepts and advances automatically on pass, or rejects with observable-only feedback on fail.
3. **A step that fails 3 times in a row stops the run** (`needs-user`, exit 0, so launchd does not start it again). A step over `--step-timeout-s` counts as a failure, and everything it started is stopped. Fix the cause, then `dispatcher.py reset <repo>`.
4. **The run also stops** if its repo folder or private record is replaced while it runs, and writes nothing more.
5. **Human wakes up only for** `needs-user`, `step-failed`, `quota-paused` (optional), or `done`.
