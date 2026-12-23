# factory-kit (1.0.1)

Autonomous Factory control plane for `Claude Code`:

- **Client role (`Claude Code`)**: PM / BA (optional research briefs, `docs/charter.md`, `docs/spec.md`, clarification answers), Independent Black-Box QA (`<repo>.scenarios/`), and Final Acceptance Judge (`verify`, independent product/functional UX on UI milestones, `accept`, `reject`).
- **Strict black-box boundary**: never prescribes internal Engineering roles, models, or stages. Invokes the external Engineering Orchestrator (`agy`, e.g., `antigravity-skills`'s `craft-kit`) as a single opaque call per round via `.handoff/`.
- **Autonomous outer loop**: `dispatcher.py`, `agy_guard.py` (macOS Seatbelt sandbox + canary gate), `launchd.py`, `pause.py`, `track.py`, `report.py`, and the live Run Panel (`hooks/`).

```mermaid
flowchart TB
    Human["Human (approves charter, resolves needs-user, Run Panel / inbox)"]
    Client["factory-kit 1.0 (Claude Code: research-brief, spec, answers, hidden QA, functional UX verify)"]
    Handoff[".handoff/ (research, questions/answers, brief, app, delivery, ux-evidence, verdict)"]
    Eng["craft-kit 0.2 (AGY-Gemini Orchestrator + AGY-Claude Partner)"]

    Human --> Client
    Client -->|"research-brief / brief / answers / verdict + opaque agy call"| Handoff
    Handoff --> Eng
    Eng -->|"research.md / questions.md / app.json / delivery.md / ux-evidence"| Handoff
    Handoff --> Client
```

See [docs/protocol.md](docs/protocol.md), [docs/how-it-works.md](docs/how-it-works.md), and [docs/portage.md](docs/portage.md).

## Tests

```bash
python3 -I -m unittest discover -s plugins/factory-kit/skills/dispatch/scripts -p 'test_*.py'
```
