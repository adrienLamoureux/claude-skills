# factory-kit (1.11.0)

Autonomous Factory control plane for `Claude Code`:

- **Client role (`Claude Code`)**: PM / BA (optional research briefs, `docs/charter.md`, `docs/spec.md`, clarification answers), Independent Black-Box QA (`<repo>.scenarios/`), and Final Acceptance Judge (`verify`, independent product/functional UX on UI milestones, `accept`, `reject`). A `react` or `web` milestone is accepted only after `Claude Code` has looked at the screens of that delivery and recorded it (`verify` skill, step 3; `staffing.py screen-review off <repo>` switches this off).
- **Strict black-box boundary**: never prescribes internal Engineering roles, models, or stages. Invokes the external Engineering Orchestrator (`agy`, e.g., `antigravity-skills`'s `craft-kit`) as a single opaque call per round via `.handoff/`. The one exception is opt-in: with the switches below on, the end of the brief says which work someone else does.
- **Contractor (`Vibe`, off by default)**: Engineering (`AGY Gemini`) may hand small, well-described jobs to `Vibe`. A script runs them in a locked copy, checks what comes back, proves and commits it. `Vibe` can write the tests before the code, and may correct a wrong test written after the milestone started (`build` and `fix` with `unittest` or vitest) when a script and then `Claude Code` agree. When the orders are back, `AGY Gemini` checks and joins them in a new, short conversation and leaves a report in `.handoff/check-report.md`.
- **Staffing by fixed rules**: no model decides who works. When `AGY Gemini` or `Claude Code` runs low the factory holds, and goes on by itself.
- **Less work for AGY (off by default)**: `Claude Code` reviews the code and builds what `Vibe` failed, `Vibe` writes the screen tests, and a run can be ended between two steps or at a points limit. Nothing has been tried with real sessions yet. See "Less work for AGY" in [skills/dispatch/SKILL.md](skills/dispatch/SKILL.md).
- **Autonomy (off by default)**: the supervising `Claude Code` session takes routine steps itself (next step, its own fix, one extra check, `factory_tool.py deliver`) and reports afterwards. The run tests new hidden checks before Engineering starts and looks again at one that failed twice; `add-fix` adds a repair milestone, and `standing-go` keeps the user's word for a set time. Scripts check the tree, locked tests, code rules and counts; a raised limit, a push and what a fix touches rest on the [playbook](skills/dispatch/references/playbook.md). `track.py hand-over` writes the page a new session starts from. Built and tested with fakes only.
- **Autonomous outer loop**: `dispatcher.py`, `agy_guard.py` (macOS Seatbelt sandbox + canary gate), `launchd.py`, `pause.py`, `track.py`, `report.py`, and the live Run Panel (`hooks/`).

```mermaid
flowchart TB
    Human["Human (approves charter, resolves needs-user, Run Panel / inbox)"]
    Client["factory-kit 1.11.0 (Claude Code: research-brief, spec, answers, hidden QA, functional UX verify)"]
    Handoff[".handoff/ (research, questions/answers, brief, app, delivery, ux-evidence, verdict)"]
    Eng["craft-kit (AGY-Gemini Orchestrator + AGY-Claude Partner)"]

    Human --> Client
    Client -->|"research-brief / brief / answers / verdict + opaque agy call"| Handoff
    Handoff --> Eng
    Eng -->|"research.md / questions.md / app.json / delivery.md / ux-evidence"| Handoff
    Handoff --> Client
    Handoff -->|"work orders, run by the script"| Vibe["Vibe (contractor, optional)"]
```

## Code rules

One checker, `code_rules.py`, judges what each delivery and each work order adds or worsens: size, complexity, copies, private names, import cycles, secrets and declared layers. Old code is left alone. `factory_tool.py allow <repo> "<key>" --reason` excuses a finding; `set-quality <repo> <file.json>` sets a product's `.quality.json` between milestones. Limits: `code_rules.py limits`. Details: "Code Rules" in [docs/protocol.md](docs/protocol.md).

## Before you switch the contractor on

- **Keep pay-as-you-go off on your Mistral account** (console.mistral.ai). `factory-kit` cannot do it for you.
- **Sign Vibe in once for the factory, with your Mistral plan and not with an API key:** `mkdir -p ~/.vibe/factory-kit && VIBE_HOME=~/.vibe/factory-kit VIBE_TOKEN_STORE=file vibe --setup`. It is separate from your own Vibe sign-in. `factory-kit` cannot see how a run is billed.
- **A product's code goes to Mistral only after you switch the contractor on for that product:** `python3 -I <plugin-root>/skills/dispatch/scripts/staffing.py contractor on <repo>`.
- **The check reader is a separate consent, off by default:** `staffing.py check-reader on <repo>` sends `docs/spec.md` and the hidden checks to Mistral, so that `Vibe` can look for mistakes in them.
- Changing reserves and clearing a Vibe stop: "Staffing" in [skills/dispatch/SKILL.md](skills/dispatch/SKILL.md).

See [docs/protocol.md](docs/protocol.md), [docs/how-it-works.md](docs/how-it-works.md), and [docs/portage.md](docs/portage.md).

## Tests

```bash
python3 -I -m unittest discover -s plugins/factory-kit/skills/dispatch/scripts -p 'test_*.py'
```
