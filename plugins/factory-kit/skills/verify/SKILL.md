---
name: verify
description: "Verify an Engineering Orchestrator delivery (tamper check, quality ratchets, suite, hidden scenarios, and the screen review of react/web milestones) and accept or reject the milestone. Use for /factory-kit:verify <repo>."
argument-hint: "<repo>"
effort: high
---

# Verify & Judge (Client)

Evaluate the Engineering Orchestrator's delivery objectively without assuming how it was built or leaking hidden scenario source code.

## Procedure

1. Run deterministic verification:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py verify <repo>`
2. Read `<repo>/.handoff/last-verify.json`, `<repo>/.handoff/delivery.md`, and `<repo>/docs/map.md` (if present).
3. **Screen review** *(`react` / `web`: required unless switched off for the product)*. Do it after the script checks pass. This conversation does it with its own browser tools, never a headless session.
   - **Reviews by `Claude Code`** (any stack): read every final review in `<repo>.logs/reviews/` whose first line names this round (`<mid>-final-*.md`; a page with `covers: only the commits since the last final review` adds to the earlier ones, it does not replace them), and check in the code whether each must-fix is solved. AGY's fix was not reviewed. Tell the user what is left.
   - **Start the app** with the `start` command of `<repo>/.handoff/app.json`, from the repo, under the lock that `verify` or the run left behind with a clean environment and an empty made-up home folder:
     `env -i HOME="$(mktemp -d)" PATH="$PATH" TMPDIR="$TMPDIR" /usr/bin/sandbox-exec -f .factory/product.sb <start>`
     Never give the app the real home folder. When the product's own run sets a data folder, a made-up home or fake tools (its start script or charter says so), set the same ones. If the app still shows the user's real data, stop it and ask the user.
     Without `.factory/product.sb`, ask the user before you start it unlocked.
   - **Look**, with made-up data only:
     - the main paths of `docs/spec.md`;
     - one failure state;
     - one empty state;
     - light and dark;
     - a narrow window;
     - the console.
   - Do **not** take Engineering's `.handoff/ux-review.md` at face value. Brand or taste trade-offs: with the product's `autonomy` switch off, ask the user; on (`staffing.py show <repo>`), take the best default that fits the charter, note it as an assumption for the return page and go on.
   - **Stop the app.** Before any git call, run `python3 -I <dispatch-skill-dir>/scripts/nested_repos.py <repo>`: the app may have moved a repository into the product, whose programs plain git would run. Exit `1`: it has set them aside; tell the user and stop. Then `git -c core.fsmonitor=false -c core.hooksPath=/dev/null -c diff.ignoreSubmodules=all status --porcelain` must be empty: a dirty tree fails the next check. Never run git there without those settings.
   - **Record the result.** With no browser tool that can open the page, say so and record nothing.
     - Nothing found: `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py screen-review <repo> --pass "<one line>"`
     - Switch on, no blocking fault: do not ask. Write the small faults to a file outside the repo and run `screen-review <repo> --pass "<one line>" --smaller <file>`. After the acceptance they all go into one fix milestone (`factory_tool.py add-fix <repo> --outcome "<one line>" --faults <file> --critical no`; the dispatch skill's playbook).
     - Switch on, a blocking fault with a clear fix: do not ask; record it with `--faults` as below. A critical one (sign-in, personal data, money, saved data that cannot be restored) is the user's.
     - Switch off, any fault: show them to the user first; the user decides whether to reject. Only on their yes (or as the line above allows), write what can be seen (no hidden check, script or path) to a file outside the repo, then run `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py screen-review <repo> --faults <file>`. This rejects the milestone, so do not also run `reject`.
   - **When a run waits for this review** (`state.json` says so): do not do step 4; that run accepts by itself, and an `accept` by hand while it works would stop it. Start it again: `python3 -I <dispatch-skill-dir>/scripts/launchd.py resume <repo> --slug <slug>`, or the way you started it before. If `--faults` said `needs-user`, the rounds are used up: ask the user before a `dispatcher.py reset`. With the switch on, no question is needed before a `reset` that only follows a faulty hidden check.
4. Only without a run (you verify by hand): if `verify` exited `0`, the tree is clean, and `delivery.md` satisfies `docs/spec.md` (`react` / `web`: the screen review is recorded as passed, or `accept` refuses):
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py accept <repo> --note "<brief summary>"`
   This regenerates `docs/map.md`, appends `.handoff/quality.csv`, writes `ACCEPTED` in `.handoff/verdict.md`, commits with `Factory-Accepted: <mid>`, and advances to the next milestone.
   Mark each warning of `last-verify.json` (`ratchets.warnings`) true or false in the note; a warning fails nothing.
5. If a ratchet finding is wrong or not worth fixing, excuse it with its key, the part before ` (line`, then verify again:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py allow <repo> "<key>" --reason "<why>"`
   It takes only a finding that blocks now, never a changed `.quality.json`, and holds while the value is no higher. It refuses while a dispatcher holds the repo: pause it first.
6. Otherwise, write concise observable feedback to `<repo>/.handoff/verdict.md` (ONLY `SCENARIO:` failure lines, tamper violations, ratchet violations, and observable spec/UX gaps — never scenario source or paths), then run:
   `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py reject <repo> --verdict-file <repo>/.handoff/verdict.md`
   Or pass `--reason "<summary>"` to auto-generate the verdict from `last-verify.json`.

Migrating a pre-1.0 `factory-kit` repo: see `<plugin-root>/docs/portage.md` and `python3 -I <dispatch-skill-dir>/scripts/factory_tool.py migrate <repo>`.
