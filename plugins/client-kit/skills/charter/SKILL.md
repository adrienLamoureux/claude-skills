---
name: charter
description: "Turn a product idea into an approved docs/charter.md and initialize a Client/Shop repository with client-kit. Use for /client-kit:charter <idea>."
argument-hint: "<idea>"
effort: high
---

# Charter (Client PM)

Turn one idea into an approved `docs/charter.md` and initialize a product repository plus its external `<repo>.scenarios/` folder. Do not write product code.

## Procedure

1. Take the idea from the argument. If empty, ask for one sentence.
2. Ask at most 10 crisp questions in one round, including target repo path (default `~/factory/<slug>`).
3. Draft the charter using `references/charter-template.md` and save it to `~/.client-kit/charters/<slug>.md` (or a user-chosen path). Keep every milestone a single user-visible outcome line (<= 200 chars).
4. Show the draft and ask: approve or change. Apply requested edits without opening a second interview round.
5. On approval, run:
   `python3 -I <verify-skill-dir>/scripts/client_tool.py init <draft-path> <dest>`
6. Report the three printed lines (`repo`, `scenarios`, `milestone`) and stop. Next step is `/client-kit:spec <repo>`.
