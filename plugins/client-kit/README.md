# client-kit

**Client-side plugin (Claude Code)** for the **Client ↔ Engineering Shop** software factory pattern across three independent quota pools.

## Three-Pool Roles

| Pool | Harness / Plugin | Role |
|---|---|---|
| **Pool 1 — Claude Code** | `claude-skills` (`client-kit`) | **PM / BA / Independent QA / Final Judge**: owns `docs/charter.md`, `docs/spec.md` (`R1..Rn`), hidden black-box scenarios (`<repo>.scenarios/<mid>/`), and final acceptance/rejection. |
| **Pool 2 — AGY Native Gemini** | `antigravity-skills` (`craft-kit`) | **Orchestrator / CTO / Head Engineering**: owns architecture, decomposition, coding, tests, refactoring, and pre-delivery checks. |
| **Pool 3 — AGY Partner Pool** | `agy` (Claude Opus/Sonnet or future rotated partners) | **Support & overflow**: optional planning support inside Orchestrator or `shop_loop.py` Client overflow on Claude rate limits (`--partner-model`). Separate quota pool from Pool 2; fails cleanly on rotation rather than silently switching to the builder model. |

## Quick Start

1. `/client-kit:charter <idea>` — interview once, approve `docs/charter.md`, initialize repo + sibling `.scenarios/`.
2. `/client-kit:spec <repo>` — write `docs/spec.md`, generate hidden scenarios, run `client_tool.py prepare`.
3. Hand off to Antigravity Orchestrator (`/craft` in `craft-kit`), or run `shop_loop.py <repo> --mode headless` (optionally with `--partner-model` and `--agy-fallback-model`).
4. `/client-kit:verify <repo>` — run tamper checks, ratchets, suite, and hidden scenarios, then accept or reject.

Protocol details: [`docs/protocol.md`](docs/protocol.md). Migrating from `factory-kit`: [`docs/portage.md`](docs/portage.md).
