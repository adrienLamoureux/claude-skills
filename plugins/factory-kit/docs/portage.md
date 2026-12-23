# Migrating from pre-1.0 `factory-kit`

If you have an existing product repo initialized by `factory-kit` 0.3–0.7 (with `docs/charter.md` and `.factory/milestones.json`), migrate non-destructively to `factory-kit` 1.0.0:

```bash
python3 -I plugins/factory-kit/skills/dispatch/scripts/factory_tool.py migrate <repo>
```

What this does:
- Reads `docs/charter.md` and `.factory/milestones.json` (read-only; legacy files are untouched).
- Preserves any milestone marked `done` as `accepted` in `.handoff/milestone.json`.
- Starts the first unfinished milestone at `spec`.
- Refuses to overwrite an existing `.handoff/milestone.json`.
- Writes the Client's own record to `.factory/record.json`. A 1.0.0 project gets it at the next `dispatcher.py run`.
