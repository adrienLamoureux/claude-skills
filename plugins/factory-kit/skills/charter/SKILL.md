---
name: charter
description: "Turn a product idea into an approved docs/charter.md and a fresh product repo for the factory-kit dispatcher. Use for /factory-kit:charter <idea>."
argument-hint: "<idea>"
effort: high
---

# Charter

Turn one idea into an approved charter and a new product repo. You do not build anything and you do not start the dispatcher.

## Procedure

1. Take the idea from the argument. If it is empty, ask for one line.
2. Ask at most 10 questions, in one round, and only those whose answers change the charter. Include where to create the repo (default `~/factory/<slug>`). Never ask a second round; decide the rest and state your assumptions in the charter.
3. Draft the charter from `references/charter-template.md` to `~/.factory-kit/charters/<slug>.md`. Keep every milestone a single line, an outcome a user can see or run, at most 200 characters, 1 to 8 of them.
4. Run `python3 -I <dispatch-skill-dir>/scripts/init_product.py check <draft>` and fix the draft until it prints `charter ok`.
5. Show the charter and ask: approve, or change. Apply a change, re-run the check, show it again. Ask no new questions.
6. On approval run `python3 -I <dispatch-skill-dir>/scripts/init_product.py init <draft> <dest>`. It refuses a non-empty folder and any folder inside a git repo; pick another folder then.
7. Print its three lines (product repo, scenarios dir, run command) and stop. Do not run the dispatcher.

After approval the user is needed only for the auth-expired, step-failed and needs-user notices.

## Stack keys

The `stack` list in the charter block holds one or more of:

- `python`: Python, standard library only.
- `node`: Node with npm packages at exact versions; the factory locks and installs them.
- `react`: React; requires `node`.
- `web`: HTML and CSS, plus popular npm UI libraries such as MUI or Tailwind; requires `node`.
- `aws-cdk`: AWS CDK in TypeScript; requires `node`. Synth-only for now: it is checked by `cdk synth` and assertion tests, and never deployed. Any deploy needs human approval, which is not built yet.

Anything that costs money or needs credentials goes in the line under the Stack heading, with the local stand-in the build will use.
