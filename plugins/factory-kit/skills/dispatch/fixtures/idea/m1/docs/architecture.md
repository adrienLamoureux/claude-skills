# Architecture

One package, `tally`, run as a module. `tally/__main__.py` reads the file named on the command line and prints the count.

Public interface: `python3 -m tally FILE`.

```json factory-app
{"kind": "cli", "cli": "python3 -m tally"}
```

## Needs approval
Nothing: no deploy, no paid service, no credentials.
