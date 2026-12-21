# client-kit

**Client-side plugin (Claude Code)** for the **Client ↔ Engineering Shop** software factory pattern.

Instead of splitting work into micro-tickets for stateless builders, `client-kit` gives Claude the **PM / BA / QA / Client** role and delegates whole milestones to a **Gemini Engineering Shop** running Antigravity Orchestrator (`craft-kit` in `gemini-skills`).

## Roles

- **Claude Opus (`charter`, `spec`, client judgment):** owns `docs/charter.md`, behavioral `docs/spec.md` (numbered `R1..Rn`), scope decisions, and final acceptance/rejection.
- **Claude Sonnet (`scenarios`):** reads only `docs/charter.md` and `docs/spec.md` (never source code) and writes hidden black-box checks to `<repo>.scenarios/<mid>/`.
- **Scripts (`verify`, `ratchets`, `shop_loop`):** zero-token tamper checks, deploy/`npx -y` guards, AST complexity/duplication/size/silencer ratchets, repo map generation, and hidden scenario execution.
- **Gemini Engineering Shop (`craft-kit`):** owns architecture, decomposition, coding, tests, and refactoring per milestone.

## Quick Start

1. `/client-kit:charter <idea>` — interview once, approve `docs/charter.md`, initialize repo + sibling `.scenarios/`.
2. `/client-kit:spec <repo>` — write `docs/spec.md`, generate hidden scenarios, run `client_tool.py prepare`.
3. Hand off to Antigravity Orchestrator (`/craft` in `craft-kit`), or run `shop_loop.py <repo> --mode headless`.
4. `/client-kit:verify <repo>` — run tamper checks, ratchets, suite, and hidden scenarios, then accept or reject.

Protocol details: [`docs/protocol.md`](docs/protocol.md).
