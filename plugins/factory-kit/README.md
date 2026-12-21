# factory-kit (1.0.0)

Autonomous Factory control plane for `Claude Code`:

- **Client role (`Claude Code`)**: PM / BA (`docs/charter.md`, `docs/spec.md`), Independent Black-Box QA (`<repo>.scenarios/`), and Final Acceptance Judge (`verify`, `accept`, `reject`).
- **Strict black-box boundary**: never prescribes internal Engineering roles, models, or stages. Invokes the external Engineering Orchestrator (`agy`, e.g., `antigravity-skills`'s `craft-kit`) as a single opaque call per round via `.handoff/`.
- **Autonomous outer loop**: `dispatcher.py`, `launchd.py`, `pause.py`, `track.py`, `report.py`, and the live Run Panel (`hooks/`).

See [docs/protocol.md](docs/protocol.md), [docs/how-it-works.md](docs/how-it-works.md), and [docs/portage.md](docs/portage.md).

## Tests

```bash
python3 -I -m unittest discover -s plugins/factory-kit/skills/dispatch/scripts -p 'test_*.py'
```
