#!/usr/bin/env bash
# Validate the marketplace manifest and every plugin in it.
#
# --strict turns warnings into failures: without it, a skill or agent with no frontmatter passes.
# check_plugins.py catches what validate passes even with --strict: invalid or duplicated YAML
# keys, unknown model or effort values, and bundled scripts or references that do not exist.
# Its tests break a plugin on purpose to prove the check still fails.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
claude plugin validate --strict "$ROOT"
for plugin in "$ROOT"/plugins/*/; do
  claude plugin validate --strict "$plugin"
done
# factory-kit's run panel has tests of its own; older CLIs have no `plugin test`.
# grep without -q: with pipefail, -q can close the pipe early and fail the pipeline.
if claude plugin --help | grep '^  test' > /dev/null; then
  claude plugin test "$ROOT/plugins/factory-kit"
else
  echo "claude plugin test: not available in this CLI, skipped"
fi
# Kit routing hooks: unit tests, and dev-kit's and campaign-kit's route.py must stay identical.
python3 "$ROOT/plugins/dev-kit/hooks/test_route.py" > /dev/null
# The code checker: dev-kit's and campaign-kit's files must be copies of factory-kit's.
for name in code_model code_facts code_facts_js code_policy code_compare code_rules; do
  for copy in dev-kit/skills/plan campaign-kit/skills/campaign; do
    cmp "$ROOT/plugins/factory-kit/skills/dispatch/scripts/$name.py" "$ROOT/plugins/$copy/scripts/$name.py"
  done
done
python3 -I "$ROOT/plugins/dev-kit/skills/plan/scripts/test_quality.py"
python3 -I "$ROOT/scripts/check_plugins.py" "$ROOT"
python3 -I "$ROOT/scripts/test_check_plugins.py"
python3 -I -m unittest discover -s "$ROOT/plugins/factory-kit/skills/dispatch/scripts" -p 'test_*.py' > /dev/null
