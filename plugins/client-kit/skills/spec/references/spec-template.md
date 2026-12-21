# Spec — <milestone-id>: <milestone-outcome>

- **architect_needed**: false (set `true` for greenfield subsystems, storage/auth/security boundaries, or breaking contract changes so `AGY-Gemini` Carbon High runs `/architect` + `AGY-Claude` reviews the design before coding)

## Requirements

- **R1**: Clear, externally observable behavior and acceptance condition.
- **R2**: Edge-case or error behavior (exact exit code, HTTP status, or output shape).

## Public Interface

- CLI usage or HTTP routes, request/response formats, and status codes.
- Do not prescribe internal file structure, classes, or helper names.

## Out of Scope

- Anything deferred to later milestones or explicitly listed in charter non-goals.

## Needs Approval

- None (or paid services/deploys with the local stand-in required for this milestone).
