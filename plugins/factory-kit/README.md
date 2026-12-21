# factory-kit

A plain Python loop that builds tickets one fresh headless session at a time. Each ticket moves through a fixed step machine, `todo -> build -> gate -> done`, chosen by the ticket's state and not by a model. Since 0.3.0 it can start from an idea: `/factory-kit:charter <idea>` interviews you once, writes an approved `docs/charter.md` and creates the product repo; the dispatcher then runs each milestone through plan, hidden scenarios, build, verify and fix.

Claude Code stays the assistant you talk to. The `dispatch` skill starts, reads and resets the dispatcher. The script itself has no LLM:

- an opus `planner` plans each milestone; a sonnet `scenario-writer` that never sees the code writes hidden checks outside the repo; a script verify runs them against the running app and failures become fix tickets (3 rounds, then you are asked);
- a `builder` session writes the code; a script gate checks owned paths, size and the ticket's test, at no cost;
- a pass is one commit in the product repo, with a `Factory-Ticket` trailer;
- a failed gate retries with a stronger model; two failed gates call one `judge` (sharpen, split or drop), then the user;
- identities are short files (`skills/dispatch/identities/`), routed by role through `config.json`;
- waits when a plan-usage window is above its limit, and stops a step that waits silently at the limit;
- survives kill -9 and restart: a half-run step is killed, quarantined and re-run, never counted as done;
- notifies you (`.factory/notify.log`) on auth expiry, three failures, a needed decision, or done;
- 0.4.0: `launchd.py install|uninstall|status` hands a run to a per-product launchd agent (skill copy outside protected folders, swap at a step boundary, agent removed when the run is done); `track.py summary|wait` reports each important event, and a cheap read-only tracker sub-session follows a run from `references/tracker-brief.md`.
- 0.4.1: every worker runs at its identity's own effort (opus `high`, sonnet and haiku `medium`), never the effort of the session that started the run.
- 0.5.0: a pause between steps, a panel and usage figures. `dispatcher.py pause <repo>` lets the current step and its gate finish, then stops the run; `launchd.py resume <repo> --slug <slug>` starts it again. `track.py report` shows tokens, cost and plan usage by role and model. A panel beside the chat shows them with Pause and Resume buttons; it needs factory-kit installed at user scope (`claude plugin install factory-kit@adrien-skills --scope user`). Tested with fakes only; the real desktop app is not checked yet.
- 0.6.0: a flow ladder. A change that fails only on size gets one trim session. A judge can answer `outside` and a repair ticket fixes one other file, then the blocked ticket is gated again. A suite check runs every test after each commit and adds a repair ticket for a new red test (`--suite CMD`, or the `suite` key of the plan's app block). Limits: one trim per ticket, at most 2 repairs per test, a repair never causes a repair. A rate limit with no reset time is waited out 3 times (`--blind-wait-s`), then it counts as a failure. New alert `suite-red`. Tested with fakes only.
- 0.7.0: worker pools. Building, verifying and a new first judge can run on Codex (ChatGPT plan) or Vibe (Mistral plan) instead of Claude, so the run does not use up your Claude allowance. `.factory/config.json` lists pools and, per role, the pools to try in order; with no `pools` key nothing changes. Each worker runs in a lock that blocks the hidden tests, your other projects, browser data and private folders, and a pool is used only after `doctor.py canary` has shown, once per tool version and repo, that the lock holds. A ticket shows who built it (`worker`, a `Factory-Worker` commit trailer, the report). A pool that is out of allowance or signed out is skipped; a step falls back to Claude only when `claude-plan` is in its role's list. A ticket that fails twice goes to a first judge on another model (advice only), then to the Opus senior judge. New alert `pool-off`. Tested with fakes, and the locks with the real tools but no model session; no real worker session has run yet. Setup steps: [`docs/how-it-works.md`](docs/how-it-works.md).

Stack: Python stdlib, Node, React, HTML/CSS and popular npm UI libraries; AWS only as CDK in TypeScript, synth only. Nothing is deployed until the phase 2 spend gate exists, and then only with human approval. Run the dispatcher without AWS or other cloud credentials in its environment.

Honest limits: the hidden scenarios are held by permission rules that no real run has proven yet, and builders are not network-isolated (details in `SKILL.md`). The worker locks were tested with the real tools and no model session; a real session under a lock is not proven until the first canary.

No other plugin is needed at runtime. Standard library only.

Tests use a fake `claude` and spend nothing: `python3 -I -m unittest discover -s plugins/factory-kit/skills/dispatch/scripts -p 'test_*.py'`.

How it works, with diagrams, for people: [`docs/how-it-works.md`](docs/how-it-works.md).

Usage, step machine, state files, launchd installer and tracker: `skills/dispatch/SKILL.md`. The textkit fixture is `skills/dispatch/fixtures/textkit/tickets.json`. The manual real runs: `skills/dispatch/scripts/e2e_textkit.py --confirm-spend` (tickets, about USD 1) and `skills/dispatch/scripts/e2e_idea.py --confirm-spend` (charter to milestones; not run yet).

```bash
claude plugin install factory-kit@adrien-skills
```
