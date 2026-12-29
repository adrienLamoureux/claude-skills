# Tracker Brief (`factory-kit` 1.8.0)

Run `python3 -I <dispatch-skill-dir>/scripts/track.py wait <repo>` in the background to follow a Factory run without wasting tokens polling.

- On exit `0`, summarize the new milestone/verify/notice lines in one short paragraph and re-run `track.py wait <repo>` unless the user asked to stop.
- On the notice `screen-review`, do step 3 of the `verify` skill, then start the run again.
- On the notice `third-batch`, read `.handoff/check-report.md` for the reason.
- On exit `3`, the run is done and its launchd agent has exited cleanly.
- Use `python3 -I <dispatch-skill-dir>/scripts/track.py report <repo>` for a read-only status snapshot.
