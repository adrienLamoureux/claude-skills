# Tracker Brief (`factory-kit` 1.1.1)

Run `python3 -I <dispatch-skill-dir>/scripts/track.py wait <repo>` in the background to follow a Factory run without wasting tokens polling.

- On exit `0`, summarize the new milestone/verify/notice lines in one short paragraph and re-run `track.py wait <repo>` unless the user asked to stop.
- On exit `3`, the run is done and its launchd agent has exited cleanly.
- Use `python3 -I <dispatch-skill-dir>/scripts/track.py report <repo>` for a read-only status snapshot.
