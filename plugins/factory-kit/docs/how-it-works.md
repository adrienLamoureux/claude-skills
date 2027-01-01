# How `factory-kit` 1.11.0 works

`factory-kit` 1.11.0 unifies the autonomous outer loop (`dispatcher.py`, `launchd.py`, `pause.py`, `track.py`, `report.py`, and the live Run Panel) with the strict black-box Client ↔ Engineering Orchestrator `.handoff/` protocol.

## Architecture & Role Boundary

```mermaid
flowchart TB
    Human["Human (approves docs/charter.md, wakes on needs-user / done)"]

    subgraph Client["claude-skills — factory-kit 1.11.0 (Claude Code)"]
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

    subgraph Eng["antigravity-skills — craft-kit (Antigravity)"]
        Orch["AGY-Gemini Orchestrator (sole Engineering Lead)"]
        Arch["AGY-Gemini Carbon High (/architect)"]
        Rev["AGY-Claude Partner (second design check)"]
        Build["AGY-Gemini Crafters (branch factory/mid)"]
    end

    subgraph Contractor["Contractor (optional, off by default)"]
        Vibe["Vibe, in a locked copy"]
        Backup["Claude Code (Sonnet), last backup, in a copy"]
    end

    Human -->|"approve charter"| PM
    Loop -->|"status / alerts"| Human
    PM --> QA --> Scenarios
    PM --> Handoff
    Loop -->|"opaque agy invocation"| Orch
    Handoff --> Orch
    Orch --> Arch
    Orch --> Build
    Arch -->|"critical work"| Rev
    Build -->|"craft_check.py --mark-delivered"| Handoff
    Orch -->|"work orders"| Handoff
    Handoff -->|"one order at a time, run by the script"| Vibe
    Vibe -->|"design check: .handoff/design-review.md"| Handoff
    Vibe -->|"checked files, committed by the script"| Handoff
    Handoff -->|"when Vibe cannot be asked and AGY Gemini runs short"| Backup
    Backup -->|"checked files, committed by the script"| Handoff
    Handoff --> Verify
    Scenarios --> Verify
```

## Milestone State Machine

```mermaid
flowchart LR
    Spec["spec (Client PM)"] --> Scenarios["scenarios (Client QA)"]
    Scenarios --> Ready["ready-for-engineering"]
    Ready -->|"opaque agy call"| Delivered["delivered"]
    Delivered -->|"verify PASS (react / web: and screen review passed)"| Accepted["accepted"]
    Delivered -->|"verify PASS, no screen review yet: the run stops"| Delivered
    Delivered -->|"screen review finds faults"| Rejected
    Delivered -->|"verify FAIL (round < max)"| Rejected["rejected"]
    Delivered -->|"verify FAIL (round == max)"| NeedsUser["needs-user"]
    Delivered -->|"claude_reviews on: broken code rules or must-fix findings"| OrdersDone
    Rejected -->|"opaque agy call"| Delivered
    Ready -->|"Engineering writes orders"| OrdersReady["orders-ready"]
    Rejected -->|"Engineering writes orders"| OrdersReady
    ReadyShop["ready-for-shop"] -->|"Engineering writes orders"| OrdersReady
    OrdersReady -->|"script runs them"| OrdersDone["orders-done"]
    OrdersDone -->|"new agy conversation: check, join"| Delivered
    OrdersDone -->|"next batch"| OrdersReady
    OrdersDone -->|"opaque agy call: blocked"| Clarify["needs-clarification"]
    Accepted -->|"next milestone"| Spec
```

## Lifecycle

1. **Human approves `docs/charter.md`** via `/factory-kit:charter <idea>`.
2. **`dispatcher.py run <repo>`** advances each milestone autonomously:
   - `spec`: `Claude Code` (Opus, high) writes behavioral requirements (`R1..Rn`).
   - `scenarios`: `Claude Code` (Sonnet, medium) writes at most 12 hidden acceptance scripts into `<repo>.scenarios/<mid>/`; a refused manifest is retried once.
     With the check reader on (off by default), `Vibe` then reads those checks once against the spec, and after doubts `Claude Code` (Sonnet) corrects or dismisses each. It is skipped when the reader is off or Vibe cannot be asked, and it never holds the run: on a failure the checks as written are handed over. The one exception: checks that cannot be restored stop the step. A correction that changes the set of scenarios is undone. Details: "Check Reading" in [protocol.md](protocol.md).
     With `autonomy` on, `Claude Code` (Opus) then tests the new checks before Engineering starts ("Testing the Hidden Checks" in [protocol.md](protocol.md)).
   - `ready-for-engineering` / `rejected`: invokes the external Engineering Orchestrator (`agy`) as a single opaque call (in `headless` mode) or pauses with the brief path (in `interactive` mode).
   - `orders-done`: `agy` checks what came back, joins the pieces and delivers, in a new conversation, and leaves a short report in `.handoff/check-report.md`. A batch that held only design checks goes on in the milestone's conversation. The table of `agy`'s jobs: "AGY's Jobs" in [protocol.md](protocol.md).
   - `delivered`: runs tamper checks, `package.json`/`app.json` guards, quality ratchets ("Code Rules" in [protocol.md](protocol.md): only new or worsened code fails; `allow` excuses one finding, or with `--present` all that block now), full test suite, and hidden scenarios. Accepts and advances automatically on pass, or rejects with observable-only feedback on fail. A `react` or `web` delivery that passes first waits for `Claude Code` to review its screens (`screen-review`; the milestone stays `delivered` and the run stops until it is started again). With `autonomy` on, a check that failed twice is first compared with the spec by `Claude Code`: a corrected one is verified again without using a round.
3. **A step that fails 3 times in a row stops the run** (`needs-user`, exit 0, so launchd does not start it again). A step over `--step-timeout-s` counts as a failure, and everything it started is stopped. Fix the cause, then `dispatcher.py reset <repo>`.
4. **The run also stops** if its repo folder or private record is replaced while it runs, and writes nothing more.
5. **Human wakes up only for** `needs-user`, `step-failed`, `screen-review` or `done`. A hold needs nobody: it is notified as `hold`, and `resumed` when it ends.

## Code Rules

A script judges the code, no model. `verify` compares the delivery with the milestone's `quality_base`, the commit of its first handoff, which an answered question does not move. Each work order is compared with `HEAD` before its commit, and Vibe is told the product's limits in the order.

The limits come from the checker, changed for one product by its optional `.quality.json` (`set-quality`, between milestones). A finding the Client holds for wrong or not worth it is excused with `allow`. Both are kept in `.factory/record.json`, and each accepted milestone adds a row to `.handoff/quality.csv`. A work order whose only fault is these rules gets a second session in the same try to mend them. Fields, format and columns: "Code Rules" in [protocol.md](protocol.md).

## Who Works (fixed rules, no model)

A script decides from what each one has left. "Low" means less is left than the reserve.

| Before | Rule |
|---|---|
| A Claude Code step (spec, scenarios, clarification) | Holds when Claude Code has under 25% of its week or 20% of its 5-hour limit left |
| An AGY Gemini session (research, engineering) | Holds under 20% of the week or 15% of the 5-hour limit |
| A new milestone | AGY Gemini also needs its weekly reserve plus what a milestone usually costs (at most 80% in total) |
| Claude Code's approval of a corrected test | Same reserves as a Claude Code step, but it never holds: under them the test stays and the batch goes on |
| Claude Code's decision about a returned or too large order | Same reserves, never holds: under them a returned piece goes to AGY Gemini and a too large order to Vibe as it is ("Returned Orders" in [protocol.md](protocol.md)) |
| Any of these, when what is left cannot be read | Holds |
| Verification | Never held: it uses no model |
| The test of new hidden checks (`autonomy`) | Part of the scenarios step: no reserve check of its own, and a failed session never holds the run |
| The look at a check that failed twice (`autonomy`) | Same reserves as a Claude Code step, and it **holds** |
| Claude Code's review of a batch or of the milestone (`claude_reviews`) | Same reserves as a Claude Code step, and it **holds** |
| Claude Code's build of an order Vibe failed (`claude_orders`) | The same: it **holds**. None of the lines below apply |
| An AGY Gemini step, with `less_agy.milestone_limit` set | The run ends once the milestone used that much of AGY's week; a started step can pass it |

For each work order, the first line that fits wins:

1. The contractor is off for this product, the order used its 2 attempts, the contractor said it is impossible as written, or it is a review or design check of files Vibe wrote: AGY Gemini does it.
2. Vibe can be asked: Vibe does it, also when AGY Gemini is low.
3. Vibe cannot be asked and it is a design check: AGY Gemini does it. It never waits and never goes to Claude Code.
4. Vibe cannot be asked and AGY Gemini is low or unreadable: the order waits.
5. AGY Gemini has under 35% of its week, Claude Code has over 50% of its week (and over its weekly reserve, if that is higher) and its 5-hour limit is not under the reserve: Claude Code (Sonnet, medium effort) does it, as the last backup. It never reviews files it wrote. With `claude_orders` on, it changes files only for an order marked `"critical": false`.
6. Otherwise AGY Gemini does it.

"Wrote" means any order commit of this milestone that touched a file under review, also from before a clarification.

The backup is on unless `claude_backup` is `false` in `staffing.json`, and only for a product where the contractor is on. It works on orders that are already written: while Vibe cannot be asked, no new ones are offered. Its session gets the same kind of copy, change rules, proof and commit as Vibe. If the session itself fails, AGY Gemini gets the order.

With `claude_orders` on, a failed order changes path: instead of going to AGY Gemini, one marked `"critical": false` that is not sensitive goes to `Claude Code`, and to AGY only if that fails too ("Returned Orders" in [protocol.md](protocol.md)). The switches, all off by default: "Less work for AGY" in [the dispatch skill](../skills/dispatch/SKILL.md).

AGY Claude has no rule: it may run out, and Engineering uses AGY Gemini instead. Setting both reserves of a worker to 0 switches its check off.

## Tests Before Code

Engineering may order the tests first (`test-first`), from a list of cases: Vibe writes them against committed stubs, and a script keeps them only when every one fails the way a test of missing code fails. The `build` order that follows has them as its proof. A script also runs that proof before the work, and afterwards breaks the new code on purpose to report what no test noticed.

When no correct code could pass a test written after the milestone started, Vibe may correct it in the same session (`build` and `fix` orders run by `unittest` or vitest). A script checks that the test did not get easier in the ways it can see, and one short Claude Code session (Sonnet, medium effort, on the user's Claude Code allowance) approves or refuses: at most 3 per batch. Engineering sees every approved correction in its results and as a commit of its own. Details: "Tests First" and "A Faulty Test" in [protocol.md](protocol.md).

## Autonomy and Hand-Over

With a product's `autonomy` switch on (off by default), the supervising `Claude Code` session takes routine steps and reports afterwards; `factory_tool.py deliver` has its fix or a cut-off delivery checked, and each such step is logged. The run then also tests new hidden checks and looks at one that failed twice. `factory_tool.py add-fix` adds a milestone that only repairs an accepted one, and `standing-go` keeps the user's word for gaps in the spec or changed tests for a set time. `track.py hand-over` writes the page a new session starts from. Details: "Autonomy", "Fix Milestones", "Standing Go" and "Hand-Over" in [protocol.md](protocol.md).

## Holds

A hold ends by itself. The dispatcher waits in its own process, shows `sleeping` with the reason, then reads again: just after a known reset, at most 30 minutes later, or every 5 minutes when no time is known. A hold counts neither as a step nor as a failure. `pause` and SIGTERM end it within seconds. While holding, the Mac may sleep. With `--hold exit` the run exits 0 instead, and nothing restarts it.

**Sign-ins.** A run starts work only when AGY is signed in (`agy login --status`: free, no model). It asks again after every AGY session that failed, and when AGY Gemini's limits cannot be read. Signed out or no network is a hold, not a failure: `sleeping`, one `sign-in` notice with the command, a look every 30 seconds, then the same step again. `state.json` lists the tools to sign in to under `signin` during that time. Any other answer leaves the failure counted. With the contractor on, a run also waits for the factory's Vibe sign-in, for at most 10 minutes after it starts (not with `--hold exit`); later, AGY Gemini does the orders until Vibe is signed in again. Claude Code is not checked.

**Vibe signs in again by itself.** When Vibe is signed out, the run opens Mistral's page in the default browser through Vibe's own editor program (`vibe-acp`), locked out of the Keychain and of the user's own `~/.vibe`. Work goes on meanwhile. The page may finish alone; a password, a code or an approval that Mistral asks for is for the user, within 5 minutes. No AI takes part. The new sign-in is made in a new folder and moved into place, so a try that fails changes nothing. One page at a time for all products, one per refusal, at most 3 in 24 hours. To switch it off, set `"vibe_auto_sign_in": false` in `~/.factory-kit/staffing.json`. By hand: `python3 skills/dispatch/scripts/vibe_signin.py`.

Limit: Vibe has no free check, so a sign-in that Mistral ended shows only at the first order.

## The Contractor: What You Must Do

- **Keep pay-as-you-go off at Mistral** (console.mistral.ai). `factory-kit` cannot switch it off, and cannot tell from a run whether you were billed.
- **Sign Vibe in once for the factory, with your Mistral plan and not with an API key.** `staffing.py contractor on` prints the command. This sign-in is separate from your own; why is in "Contractor Lock" in [protocol.md](protocol.md).
- **A product's code goes to Mistral only after you switch the contractor on for that product:** `staffing.py contractor on <repo>`. `off` stops it.
- **The check reader has its own consent**, off by default: `staffing.py check-reader on|off <repo>`. It sends `docs/spec.md` and the hidden checks of each milestone to Mistral. The pay-as-you-go and sign-in rules above hold for it too; no sign-in page opens on its behalf.
- To change reserves, or to clear a Vibe stop, see "Staffing" in [the dispatch skill](../skills/dispatch/SKILL.md).
