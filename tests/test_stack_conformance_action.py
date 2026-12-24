"""Run the shared stack composite against real PR and standalone Git trees."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ACTION = Path(__file__).resolve().parents[1] / ".github/actions/stack-conformance"
AUTH = ACTION.parent / "auth-surface-guard/check.py"


class StackConformanceActionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        (self.repo / "atlas.hcl").write_text("# Inherited, not in the stack baseline.\n")
        signup = self.repo / "src/app/signup/page.tsx"
        signup.parent.mkdir(parents=True)
        signup.write_text("export default function Signup() {}\n")
        self.base = self.commit()
        (self.repo / "README.md").write_text("# Unrelated edit\n")
        self.head = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def run_action(self, event_name, *, pr_base="", mq_base="", repo=None, repository="example/app", visibility="private", **overrides):
        manifest = yaml.safe_load((ACTION / "action.yml").read_text())
        step, = manifest["runs"]["steps"]
        inputs = {name: metadata["default"] for name, metadata in manifest["inputs"].items()}
        inputs.update(overrides)
        context = {
            "inputs": inputs,
            "github": {"token": "", "sha": self.head, "event": {
                "pull_request": {"base": {"sha": pr_base}},
                "merge_group": {"base_sha": mq_base},
                "repository": {"visibility": visibility},
                "before": self.base,
                "inputs": {"code-base": ""},
            }},
        }

        def resolve(value):
            if value == "${{ github.action_ref || github.sha }}":
                return self.head
            if not value.startswith("${{"):
                return value
            result = context
            for key in value[3:-2].strip().split("."):
                result = result[key]
            return resolve(result)

        env = {**os.environ, **{key: resolve(value) for key, value in step["env"].items()}}
        env.update(GITHUB_EVENT_NAME=event_name, GITHUB_REPOSITORY=repository, GITHUB_ACTION_PATH=str(ACTION),
                   RUNNER_TEMP=str(self.root), GITHUB_OUTPUT=str(self.root / "output"))
        result = subprocess.run(
            [step["shell"], "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            cwd=repo or self.repo, env=env, capture_output=True, text=True, check=False,
        )
        report = self.root / "stack-conformance-report.json"
        return result, json.loads(report.read_text()) if report.exists() else None

    def assert_result(self, result, report, *, status, base):
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertEqual(report["base_commit"], base)

    def test_portfolio_uses_event_base_and_checked_tree_even_with_caller_overrides(self):
        (self.repo / "sylphx.toml").write_text('[env.VISZY_PROVIDER_GUARD]\nmodel = "meta/muse-ember-latest"\n')
        self.head = self.commit()
        for event, repo in (("pull_request", "SylphxAI/viszy.ai"), ("merge_group", "EpiowAI/epiow-minutes")):
            with self.subTest(event=event):
                result, _ = self.run_action(event, repository=repo, pr_base=self.base, mq_base=self.base,
                                            base=self.head, head=self.base)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("sylphx.toml:1: storefront-switch", result.stdout)
                self.assertIn("sylphx.toml:2: vendor-model", result.stdout)

    def test_explicit_base_wins(self):
        for event in ("pull_request", "pull_request_target", "merge_group", "push"):
            with self.subTest(event=event):
                result, report = self.run_action(event, base=self.base, pr_base=self.head, mq_base=self.head)
                self.assert_result(result, report, status=0, base=self.base)

    def test_pull_requests_use_pr_base(self):
        for event in ("pull_request", "pull_request_target"):
            with self.subTest(event=event):
                result, report = self.run_action(event, pr_base=self.base, mq_base=self.head)
                self.assert_result(result, report, status=0, base=self.base)
                self.assertIn("inherited departure", result.stdout)

    def test_merge_group_uses_queue_base(self):
        result, report = self.run_action("merge_group", pr_base=self.head, mq_base=self.base)
        self.assert_result(result, report, status=0, base=self.base)

    def test_runner_spend_uses_committed_workflows_in_sparse_checkout(self):
        workflow = self.repo / ".github/workflows/ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("on: workflow_dispatch\njobs:\n  build:\n    runs-on: sylphx-linux-control\n")
        base = self.commit()
        for selector in ("ubuntu-latest", "${{ vars.RUNNER }}"):
            workflow.write_text("on: workflow_dispatch\njobs:\n  build:\n    runs-on: " + selector + "\n")
            self.head = self.commit()
            self.git("sparse-checkout", "set", "src")
            self.assertFalse(workflow.exists())
            for visibility in ("private", "internal", "", "public"):
                with self.subTest(selector=selector, visibility=visibility):
                    result, report = self.run_action("merge_group", mq_base=base, repository="Cubeage/game",
                                                     visibility=visibility)
                    self.assert_result(result, report, status=int(visibility != "public"), base=base)
                    rules = [r["rule"] for r in report["new_line_ratchets"]]
                    self.assertEqual(rules, [] if visibility == "public" else ["private-runner-spend"])
            self.git("sparse-checkout", "disable")

    def test_workflow_check_does_not_import_from_consumer(self):
        workflow = self.repo / ".github/workflows/ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("on: push\njobs:\n  build:\n    runs-on: sylphx-linux-control\n")
        for module in ("yaml", "private_runner_spend"):
            (self.repo / f"{module}.py").write_text("from pathlib import Path\nPath('imported').touch()\n")
        self.head = self.commit()
        result, report = self.run_action("pull_request", pr_base=self.base, repository="SylphxAI/example")
        self.assert_result(result, report, status=0, base=self.base)
        self.assertFalse((self.repo / "imported").exists())

    def test_standalone_events_audit_the_full_head(self):
        for event in ("push", "workflow_dispatch", "schedule"):
            with self.subTest(event=event):
                result, report = self.run_action(event, pr_base=self.base, mq_base=self.base)
                self.assert_result(result, report, status=1, base=None)
                self.assertIn("migration-config atlas.hcl atlas", result.stdout)

    def test_full_tree_push_exempts_comparisons_but_rejects_product_react(self):
        (self.repo / "atlas.hcl").unlink()
        for directory in ("tools/bench/compare_radix", "benches/react", "web"):
            path = self.repo / directory / "package.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"dependencies":{"react":"19"}}')
        self.head = self.commit()
        result, report = self.run_action("push")
        self.assert_result(result, report, status=1, base=None)
        errors = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(errors), 1, result.stdout)
        self.assertIn("web-runtime web/package.json react", errors[0])

        (self.repo / "web/package.json").unlink()
        self.head = self.commit()
        result, report = self.run_action("push")
        self.assert_result(result, report, status=0, base=None)

    def test_pr_base_does_not_exempt_new_departures(self):
        (self.repo / "drizzle.config.ts").touch()
        self.commit()
        result, report = self.run_action("pull_request", pr_base=self.base)
        self.assert_result(result, report, status=1, base=self.base)
        self.assertIn("new departure from the default stack: 'migration-config drizzle.config.ts drizzle'", result.stdout)

    def test_tree_ratchets_take_inheritance_from_the_event_base(self):
        (self.repo / "atlas.hcl").unlink()
        settings = self.repo / "service.conf"
        settings.write_text("api.compute.sylphx.com\n")
        migrations = self.repo / "migrations"
        migrations.mkdir()
        (migrations / "01.sql").write_text("ALTER TABLE foo ENABLE ROW LEVEL SECURITY;\n")
        server = self.repo / "src/server.py"
        server.write_text('@app.post("/partner-api/v1")\ndef wholesale():\n    pass\n')
        base = self.commit()
        settings.write_text("api.compute.sylphx.com\n" * 2)
        (migrations / "02.sql").write_text("ALTER TABLE bar ENABLE ROW LEVEL SECURITY;\n")
        server.write_text(server.read_text() + 'app.add_route("/partner-api/v1/grant", grant)\n')
        self.head = self.commit()
        for event, refs in (("pull_request", {"pr_base": base}), ("merge_group", {"mq_base": base})):
            with self.subTest(event=event):
                result, report = self.run_action(event, **refs)
                self.assert_result(result, report, status=1, base=base)
                for rule in ("retired-split-api-hostname", "rls-without-force", "bespoke-partner-wholesale-route"):
                    self.assertEqual(result.stdout.count(f"::error::new {rule}"), 1, result.stdout)
        result, report = self.run_action("push")
        self.assert_result(result, report, status=0, base=None)

    def test_zk_ratchets_use_event_base_and_caller_org(self):
        (self.repo / "atlas.hcl").unlink()
        sources = {
            "src/server.py": 'label = "native_postgres"\n',
            "apps/compute/docs/help.mdx": "fenced holder\n",
            "profile/README.md": "https://mark.sylphx.com\n",
            "docs/privacy.md": "OpenRouter\n",
        }
        for path, text in sources.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        base = self.commit()
        for path, text in sources.items():
            (self.repo / path).write_text(text * 2)
        self.head = self.commit()
        for event, refs in (("pull_request", {"pr_base": base}),
                            ("merge_group", {"mq_base": base}),
                            ("push", {"base": base})):
            with self.subTest(event=event):
                result, report = self.run_action(event, repository="Cubeage/cubeage-platform", **refs)
                self.assert_result(result, report, status=1, base=base)
                for rule in ("zk-internal-api-plumbing-leak", "zk-public-docs-split-brain-leak",
                             "zk-cross-entity-whitelabel-leak", "zk-public-legal-vendor-leak"):
                    self.assertEqual(result.stdout.count(f"::error::new {rule}"), 1, result.stdout)
        result, report = self.run_action("push", repository="Cubeage/cubeage-platform")
        self.assert_result(result, report, status=0, base=None)
        self.assertNotIn("::error::new zk-", result.stdout)

    def test_stack_fetches_shallow_base_for_both_auth_modes(self):
        # First full-mode adoption can only record a finding inherited from the base.
        baseline = self.repo / ".github/auth-departures.txt"
        baseline.parent.mkdir()
        baseline.write_text(subprocess.check_output(
            ["python3", str(AUTH), "--mode", "full", "--head", self.base, "--print-baseline"],
            cwd=self.repo, text=True,
        ))
        self.assertIn("AUTH-R1", baseline.read_text())
        self.head = self.commit()
        for mode in ("diff", "full"):
            with self.subTest(mode=mode):
                shallow = self.root / mode
                subprocess.run(["git", "clone", "-q", "--depth=1", self.repo.as_uri(), str(shallow)], check=True)
                check_base = ["git", "-C", str(shallow), "cat-file", "-e", f"{self.base}^{{commit}}"]
                self.assertNotEqual(subprocess.run(check_base, capture_output=True).returncode, 0)
                overrides = {"auth-surface": mode}
                if mode == "full":
                    overrides["auth-baseline"] = ".github/auth-departures.txt"
                result, report = self.run_action("pull_request", pr_base=self.base, repo=shallow, **overrides)
                self.assert_result(result, report, status=0, base=self.base)
                self.assertEqual(subprocess.run(check_base, capture_output=True).returncode, 0)
                self.assertIn(f"auth-surface-guard: {mode} audit, 0 violation(s), 0 baseline error(s)", result.stdout)
