# client-kit

**Client-side plugin (`Claude Code`)** for the **Proposition B** 3-actor software factory — clearly separating **`Claude Code`**, **`AGY-Gemini`**, and **`AGY-Claude`** to save tokens across all three quota buckets every week.

## Three-Actor Roles (Proposition B)

| Actor | App / Quota Bucket | Role |
|---|---|---|
| **`Claude Code`** | Anthropic `claude` CLI / Desktop (Claude Pro) | **Client — PM / BA / Independent QA / Final Judge**: owns `docs/charter.md`, `docs/spec.md` (`R1..Rn` + `architect_needed`), hidden black-box scenarios (`<repo>.scenarios/<mid>/`), and final acceptance/rejection. |
| **`AGY-Gemini`** | Google Antigravity (Google AI Pro native Gemini bucket) | **Engineering Lead & Crafters**: **Carbon High** Architect (triggered deterministically for `docs/architecture.md` + ADR) and **Orchestrator (Neon High + Helium Medium)** Crafters. |
| **`AGY-Claude`** | Google Antigravity (Google AI Pro separate Partner bucket) | **Engineering Staff Reviewer**: runs Design Reviews right after `AGY-Gemini` Carbon, pre-delivery side reviews (`crafter-auditor`), and periodic architecture health checks every 3 milestones. Never drains `AGY-Gemini` or `Claude Code`. |

## Quick Start

1. `/client-kit:charter <idea>` — interview once on **`Claude Code`**, approve `docs/charter.md`, initialize repo + sibling `.scenarios/`.
2. `/client-kit:spec <repo>` — write `docs/spec.md` (`R1..Rn` + `architect_needed: true|false`), generate hidden checks via `client-qa`, run `client_tool.py prepare`.
3. When triggered (M1, `architect_needed: true`, Round 2+ rejection, or every 3rd accepted milestone): **`AGY-Gemini`** (Carbon High) runs `/architect` -> **`AGY-Claude`** runs Design Review -> `client_tool.py design-ok`.
4. **`AGY-Gemini`** (Neon High + Helium Medium) runs `/craft`, with an **`AGY-Claude`** pre-delivery side review before marking `delivered`.
5. `/client-kit:verify <repo>` — **`Claude Code`** verifies tamper checks, ratchets, suite, and hidden scenarios, then accepts or rejects.

Protocol details: [`docs/protocol.md`](docs/protocol.md). Migrating from `factory-kit`: [`docs/portage.md`](docs/portage.md).
