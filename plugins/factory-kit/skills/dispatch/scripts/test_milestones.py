"""Tests for milestones.py. Run: python3 -I plugins/factory-kit/skills/dispatch/scripts/test_milestones.py"""
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import milestones as ms  # noqa: E402


def ticket(tid="count-words", **kw):
    t = {"id": tid, "title": "t", "body": "b", "owns": ["tally/*.py", "tests/test_count.py"],
         "test": "python3 -m unittest discover -s tests -t .", "max_lines": 120}
    t.update(kw)
    return t


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state" / "milestones.json"
        self.m = ms.Milestones.create(self.path, [("m1", "one"), ("m2", "two")])

    def test_create_then_load_is_idempotent(self):
        self.m.planned("m1", [ticket()])
        again = ms.Milestones.create(self.path, [("m9", "other")])
        self.assertEqual([m["id"] for m in again.items], ["m1", "m2"])
        self.assertEqual(again.get("m1")["state"], "scenarios")

    def test_bad_file(self):
        self.path.write_text("{nope")
        with self.assertRaises(ms.MilestoneError):
            ms.Milestones(self.path)
        self.path.write_text('{"version": 1, "milestones": [{"id": "m1", "outcome": "x", "state": "weird"}]}')
        with self.assertRaises(ms.MilestoneError):
            ms.Milestones(self.path)

    def test_transitions(self):
        self.assertEqual(self.m.current()["id"], "m1")
        self.m.failed("m1", ["bad"])
        self.assertEqual(self.m.get("m1")["state"], "plan")
        self.assertEqual(self.m.get("m1")["last_failure"], ["bad"])
        self.m.planned("m1", [ticket()])
        self.assertEqual(self.m.get("m1")["state"], "scenarios")
        self.assertEqual(self.m.get("m1")["last_failure"], [])
        self.m.scenarios_ready("m1")
        self.assertEqual(self.m.get("m1")["state"], "build")
        self.m.verified("m1")
        self.assertEqual(self.m.current()["id"], "m2")
        self.m.verified("m2")
        self.assertIsNone(self.m.current())
        self.assertEqual(ms.Milestones(self.path).get("m2")["state"], "done")

    def test_verify_failed_cap(self):
        self.assertEqual(self.m.verify_failed("m1", ["a"] * 50, 3), "fix")
        self.assertEqual(len(self.m.get("m1")["verify_failure"]), 40)
        self.m.fixed("m1", [ticket("fix-1")])
        self.assertEqual(self.m.get("m1")["state"], "build")
        self.assertEqual(self.m.verify_failed("m1", ["b"], 3), "fix")
        self.assertEqual(self.m.verify_failed("m1", ["c"], 3), "needs-user")
        m1 = self.m.get("m1")
        self.assertEqual(m1["note"], "verify failed 3 times")
        self.assertEqual(m1["verify_rounds"], 3)

    def test_reopen(self):
        self.m.verify_failed("m1", ["x"], 1)
        self.assertEqual(self.m.reopen(), ["m1"])
        m1 = self.m.get("m1")
        self.assertEqual((m1["state"], m1["verify_rounds"], m1["note"]), ("build", 0, ""))
        self.assertEqual(self.m.reopen(), [])

    def test_all_tickets_order(self):
        self.m.planned("m2", [ticket("b-two")])
        self.m.planned("m1", [ticket("a-one")])
        self.m.fixed("m1", [ticket("a-fix")])
        self.assertEqual([t["id"] for t in self.m.all_tickets()], ["a-one", "a-fix", "b-two"])


class ParseTests(unittest.TestCase):
    def test_last_block_wins(self):
        text = ('```json tickets\n[{"id": "a"}]\n```\nmore\n```json tickets\n[{"id": "b"}]\n```\n')
        self.assertEqual(ms.parse_tickets(text), [{"id": "b"}])

    def test_none_cases(self):
        self.assertIsNone(ms.parse_tickets("no block"))
        self.assertIsNone(ms.parse_tickets("```json tickets\n{bad\n```\n"))
        self.assertIsNone(ms.parse_tickets('```json tickets\n{"id": "a"}\n```\n'))


class CheckTests(unittest.TestCase):
    def bad(self, raw, taken=(), limit=3):
        with self.assertRaises(ms.MilestoneError):
            ms.check_tickets(raw, set(taken), limit)

    def test_valid(self):
        out = ms.check_tickets([ticket(), ticket("other")], set(), 3)
        self.assertEqual([t["id"] for t in out], ["count-words", "other"])

    def test_count(self):
        self.bad("nope")
        self.bad([])
        self.bad([ticket(f"t-{i}") for i in range(4)])

    def test_ids(self):
        self.bad([ticket(), ticket()])
        self.bad([ticket()], taken=["count-words"])
        self.bad([ticket("m2")])
        self.bad([ticket("Bad Id")])

    def test_store_rules(self):
        t = ticket()
        del t["body"]
        self.bad([t])

    def test_max_lines(self):
        self.bad([ticket(max_lines=500)])
        ms.check_tickets([ticket(max_lines=400)], set(), 3)

    def test_forbidden_owns(self):
        for owns in (["package.json"], ["package-lock.json"], [".gitignore"], ["docs/spec.md"],
                     ["docs/*"], ["*.json"], ["node_modules/**"], [".factory/x"], ["../x.py"], ["/etc/x"]):
            self.bad([ticket(owns=owns)])
        ms.check_tickets([ticket(owns=["src/*.js", "tests/x.test.js"])], set(), 3)

    def test_protected_owns(self):
        for owns in (".claude/settings.json", ".claude/*", ".git/hooks/x", ".mcp.json", "CLAUDE.md",
                     "CLAUDE.local.md", ".CLAUDE/settings.json", "./.claude/x", "claude.MD", ".Git/config",
                     "src/CLAUDE.md", "docs/claude.md", "app/.claude/settings.json", "a/b/CLAUDE.local.md",
                     "pkg/.mcp.json", "x/.git/config", "app/.claude/*"):
            self.bad([ticket(owns=[owns])])
        ms.check_tickets([ticket(owns=["src/.claude-notes.js", "src/claude_client.py", ".github/x"])],
                         set(), 3)

    def test_is_protected_path(self):
        for path in (".claude/x", "src/CLAUDE.md", "docs/claude.md", "app/.claude/settings.json",
                     "a/.git/hooks/x", ".mcp.json", "sub/.MCP.json", "CLAUDE.local.md", "a/b/Claude.Local.MD",
                     "./.claude", "a\\.claude\\x"):
            self.assertTrue(ms.is_protected_path(path), path)
        for path in (".github/x", "src/claude_client.py", "docs/guide.md", "src/.claude-notes.js", "",
                     "claude.md.bak", "src/gitignore"):
            self.assertFalse(ms.is_protected_path(path), path)

    def test_protected_globs(self):
        for owns in ("**", "*/**", ".*/**", ".c*/**", "[.]claude/**", ".CL*/**", ".g*/**", "*",
                     "*/agents/*.md", "*/commands/*.md", "*/skills/**", "*/settings.local.json",
                     "**/*.local.json", ".claude*/**", "*/*.md"):
            self.bad([ticket(owns=[owns])])
        ms.check_tickets([ticket(owns=[".github/**", "docs/guide/**", "src/**"])], set(), 3)

    def test_npx_auto_yes(self):
        for test in ("npx -y cowsay", "npx --yes x", "npm exec --yes -- x", "npx --yes=true x",
                     "npm exec -y x", "npm x --yes y", "npm --yes exec x", "npm x -y y", "npx -yq x",
                     "npx -qy x", "npx --yes=1 x", "npx --yes=TRUE x", "npm_config_yes=true npx x",
                     "NPM_CONFIG_YES=1 npm exec x", "npx --npm_config_yes x", "npm exec --npm-config-yes x",
                     "npm test && npx -y x"):
            self.bad([ticket(test=test)])
            self.assertTrue(ms.npx_auto_yes(test), test)
        for test in ("npx vitest run", "npm test", "npm exec vitest", "npx --yes=false x", "npm run x -- --coverage",
                     "npm x vitest", "npx --no-install vitest", "node --test",
                     "python3 -c \"import os; print(os.environ.get('npm_config_yes') == 'false')\""):
            self.assertIsNone(ms.forbidden_test(test), test)
            self.assertFalse(ms.npx_auto_yes(test), test)

    def test_deploy_command(self):
        for cmd in ("cdk deploy", "npx cdk bootstrap", "cdk destroy", "npx aws-cdk deploy",
                    "npx -p aws-cdk cdk deploy", "npm run cdk -- deploy", "sam deploy --guided",
                    "terraform apply", "terraform -chdir=infra destroy", "pulumi up", "pulumi destroy",
                    "serverless deploy", "sls deploy", "vercel", "vercel --prod", "npx vercel --prod",
                    "npm exec vercel", "npm x -- vercel deploy", "vercel@latest deploy", "netlify deploy --prod",
                    "firebase deploy", "fly deploy", "flyctl launch", "wrangler deploy", "wrangler publish",
                    "railway up", "heroku create", "gcloud run deploy", "az group create", "aws s3 sync . s3://b",
                    "kubectl apply -f x.yaml", "kubectl create ns x", "helm install x y", "helm upgrade x y",
                    "docker push img", "npm publish", "npm --yes publish", "stripe listen", "pnpm dlx vercel",
                    "yarn dlx netlify deploy", "bunx vercel",
                    "npm test && cdk deploy", "npm test; terraform apply", "npm test | vercel", "npm test&&vercel --prod",
                    "NODE_ENV=x vercel", "env X=1 aws sts get-caller-identity", "/usr/local/bin/aws s3 ls",
                    "./node_modules/.bin/vercel --prod", "sh -c 'terraform apply'", "bash -c \"npm test && fly deploy\"",
                    "npm test\nfly deploy", "npx firebase-tools deploy", "npx netlify-cli deploy --prod",
                    "npx @railway/cli up", "npx firebase-tools@13 deploy", "npx ntl deploy", "npx tofu apply",
                    "yarn vercel --prod", "pnpm vercel --prod", "bun vercel --prod", "pnpm firebase deploy",
                    "bash -lc 'terraform apply'", "sh -ec 'vercel --prod'", "zsh -xc 'fly deploy'",
                    "tofu apply", "pnpm publish", "yarn publish", "yarn npm publish", "bun publish",
                    "pnpm -r publish", "pnpm --filter web vercel --prod", "pnpm --filter infra exec cdk deploy",
                    "pnpm --filter infra cdk deploy", "yarn workspace infra cdk deploy",
                    "yarn workspace infra sam deploy", "pnpm --filter infra run deploy"):
            self.assertTrue(ms.deploy_command(cmd), cmd)
        for cmd in ("cdk synth", "npx cdk synth", "vercel dev", "vercel build", "npx vercel build --prod",
                    "npm test", "npm run build", "npm run publish-docs", "npm run x", "npx aws-cdk synth",
                    "npx vitest run", "npx vitest run aws", "node --test", "python3 -m unittest",
                    "python3 -m pytest -k deploy", "terraform plan", "terraform validate", "kubectl get pods",
                    "docker build -t x .", "helm template x", "npm install aws-cdk-lib", "pnpm exec vitest",
                    "echo 'aws is cool'", "npm test && npm run lint", "python3 -m unittest 'unterminated",
                    "vite build", "node server.js", "npx cdk synth", "yarn test", "pnpm build", "yarn run build",
                    "pnpm run build", "yarn install", "bun test", "bash -lc 'npm test'", "npx firebase-tools login",
                    "pnpm --filter aws test", "pnpm --filter stripe test", "pnpm -C heroku test",
                    "yarn --cwd aws test", "pnpm --filter gcloud dev", "pnpm -F web test", "pnpm --dir app test",
                    "pnpm -r test", "pnpm -w test", "yarn workspace web test", "bun --hot src/index.ts",
                    "pnpm --filter web build", "yarn --silent test", "pnpm publish-docs"):
            self.assertFalse(ms.deploy_command(cmd), cmd)

    def test_forbidden_tests(self):
        for test in ("npm ci", "npm install left-pad", "npm i", "npx cdk deploy", "npx cdk bootstrap",
                     "cdk destroy", "bash -c 'pytest'", "pytest", "python3 'unterminated",
                     "npx vercel --prod", "npm exec firebase deploy", "npm publish", "npm test && aws s3 ls",
                     "npm test && terraform apply", "npx wrangler deploy", "npm x heroku"):
            self.bad([ticket(test=test)])
        for test in ("npm test", "npx cdk synth", "node --test", "python3 -m unittest", "npx vercel build",
                     "npm run build && npm test"):
            self.assertIsNone(ms.forbidden_test(test), test)
        self.assertIn("deploy", ms.forbidden_test("npx vercel --prod"))


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path("/r/repo")
        self.m = {"id": "m1", "outcome": "Counts words", "verify_failure": ["- m1/a: title", "  SCENARIO: got 3"],
                  "last_failure": []}

    def test_plan(self):
        p = ms.plan_prompt(self.repo, self.m, 1, 2, ["x-1"], 8)
        self.assertTrue(p.startswith("Working directory: /r/repo\nMilestone m1 (1 of 2): Counts words\n"))
        for d in ms.DOCS:
            self.assertIn(f"/r/repo/{d}", p)
        self.assertIn("1 to 8", p)
        self.assertIn("x-1", p)
        self.assertNotIn("rejected", p)
        self.m["last_failure"] = ["id reused"]
        self.assertIn("id reused", ms.plan_prompt(self.repo, self.m, 1, 2, [], 8))

    def test_scenarios(self):
        p = ms.scenarios_prompt(self.repo, Path("/r/repo.scenarios/m1"), self.m, 12)
        self.assertTrue(p.startswith("Working directory: /r/repo.scenarios/m1\nMilestone m1: Counts words\n"))
        self.assertNotIn("(1 of", p)
        self.assertIn("/r/repo/docs/charter.md", p)
        self.assertIn("1 to 12", p)

    def test_fix(self):
        self.m["last_failure"] = ["too many"]
        p = ms.fix_prompt(self.repo, self.m, 3)
        self.assertTrue(p.startswith("Working directory: /r/repo\nMilestone m1: Counts words\n"))
        self.assertIn("SCENARIO: got 3", p)
        self.assertIn("too many", p)
        self.assertIn("1 to 3", p)
        self.assertNotIn(".scenarios", p)


if __name__ == "__main__":
    unittest.main()
