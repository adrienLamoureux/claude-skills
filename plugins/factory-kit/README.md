# factory-kit

A plain Python loop that builds tickets one fresh headless session at a time. Each ticket moves through a fixed step machine, `todo -> build -> gate -> done`, chosen by the ticket's state and not by a model.

Claude Code stays the assistant you talk to. The `dispatch` skill starts, reads and resets the dispatcher. The script itself has no LLM:

- a `builder` session writes the code; a script gate checks owned paths, size and the ticket's test, at no cost;
- a pass is one commit in the product repo, with a `Factory-Ticket` trailer;
- a failed gate retries with a stronger model; two failed gates call one `judge` (sharpen, split or drop), then the user;
- identities are short files (`skills/dispatch/identities/`), routed by role through `config.json`;
- waits when a plan-usage window is above its limit, and stops a step that waits silently at the limit;
- survives kill -9 and restart: a half-run step is killed, quarantined and re-run, never counted as done;
- notifies you (`.factory/notify.log`) on auth expiry, three failures, a needed decision, or done.

`codex` is a routing stub. No other plugin is needed at runtime. Standard library only.

Tests use a fake `claude` and spend nothing: `python3 -I -m unittest discover -s plugins/factory-kit/skills/dispatch/scripts -p 'test_*.py'`.

Usage, step machine, state files and launchd install: `skills/dispatch/SKILL.md`. The textkit fixture is `skills/dispatch/fixtures/textkit/tickets.json`. The one manual real run (about USD 1): `skills/dispatch/scripts/e2e_textkit.py --confirm-spend`.

```bash
claude plugin install factory-kit@adrien-skills
```
