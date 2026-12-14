# factory-kit

Phase 1 of the software factory (`prototypes/software-factory/DESIGN.md`): a plain Python dispatcher that keeps a campaign-kit loop going. It was built because campaign-kit's LLM orchestrator ended its turn early in 2 of 4 trial runs.

Claude Code stays the assistant you talk to. The `dispatch` skill starts, reads and resets the dispatcher. The script itself has no LLM:

- derives each step from `campaign_tool.py next`;
- runs it as one fresh headless session on the routed backend (`claude` only in phase 1; `codex` is a stub);
- waits when a plan-usage window is above its limit, and stops a step that waits silently at the limit;
- survives kill -9 and restart: a half-run step is killed, quarantined and re-run, never counted as done;
- notifies you (`.factory/notify.log`) on auth expiry, three failures, a needed decision, or done.

Standard library only. Tests use a fake `claude` and spend nothing: `python3 -I -m unittest discover -s plugins/factory-kit/skills/dispatch/scripts -p 'test_*.py'`.

Phase 1's allowed tools are the textkit fixture's: do not point the dispatcher at a real repo, because its steps cannot run the tools they need and each failed session burns usage.

Usage, state files and launchd install: `skills/dispatch/SKILL.md`. The one manual real run (about USD 1): `skills/dispatch/scripts/e2e_textkit.py --confirm-spend`.

```bash
claude plugin install factory-kit@adrien-skills
```
