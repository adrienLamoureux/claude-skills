---
name: charter
description: "Turn a product idea into an approved docs/charter.md and a fresh product repo for factory-kit. Use for /factory-kit:charter <idea>."
argument-hint: "<idea>"
effort: high
---

# Charter

Turn one idea into an approved charter and a new product repo. You do not build anything and you do not start the dispatcher.

## Procedure

1. Take the idea from the argument. If it is empty, ask for one line.
2. Ask at most 10 questions, in one round, and only those whose answers change the charter. Include where to create the repo (default `~/factory/<slug>`). Never ask a second round; decide the rest and state your assumptions in the charter.
3. Draft the charter from `references/charter-template.md` to `~/.factory-kit/charters/<slug>.md`. Keep every milestone a single line, an outcome a user can see or run, at most 200 characters, 1 to 12 of them.
4. Run `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py check-charter <draft>` and fix the draft until it prints `charter ok`.
5. Show the charter and ask: approve, or change. Apply a change, re-run the check, show it again. Ask no new questions.
6. On approval run `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py init <draft> <dest>`. It refuses a non-empty folder and any folder inside a git repo.
7. For a new React product, write `{"version": 1, "atomic": "<components folder>"}`, with the folder the charter names, to `~/.factory-kit/charters/<slug>.quality.json` and run `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py set-quality <dest> <that file>`. It commits the file as the product's `.quality.json`.
8. Print the three lines (`repo:`, `scenarios:`, `run:`) and stop.

## Layers, later

Once `docs/architecture.md` exists, add `layers` to the product's `.quality.json` from it: a list of `{"name", "paths", "forbid"}`, top layer first, such as routes, services, store. Run `set-quality` between milestones only: it refuses once a milestone has started, or while a dispatcher holds the repo. Format: "Code Rules" in `<plugin-root>/docs/protocol.md`.

## Stack keys

- `python`: Python, standard library only.
- `node`: Node with npm packages at exact versions.
- `react`: React; requires `node`.
- `web`: HTML/CSS plus popular npm UI libraries; requires `node`.
- `aws-cdk`: AWS CDK in TypeScript; requires `node`. Synth-only (never deployed).
