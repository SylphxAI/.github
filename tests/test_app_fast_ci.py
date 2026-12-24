"""Contract tests for reusable .github/workflows/app-fast-ci.yml."""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github/workflows/app-fast-ci.yml"


class AppFastCiWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.raw = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.doc = yaml.load(self.raw, Loader=yaml.BaseLoader)

    def test_reusable_control_plane_contract(self):
        call = self.doc["on"]["workflow_call"]
        inputs = call["inputs"]
        outputs = call["outputs"]
        self.assertEqual(inputs["global-patterns"]["default"], "")
        self.assertEqual(inputs["runner"]["default"], "sylphx-linux-small")
        self.assertEqual(inputs["workflow-lint-mode"]["default"], "enforce")
        for out_key in ("short-circuit", "matched-commit", "tree-sha", "base", "run", "changed"):
            self.assertIn(out_key, outputs)

        plan = self.doc["jobs"]["plan"]
        self.assertIn("sylphx-linux-small", plan["runs-on"])
        self.assertIn("sylphx-linux-merge", plan["runs-on"])
        self.assertNotIn("sylphx-linux-standard", plan["runs-on"])
        self.assertNotIn("sylphx-linux-large", plan["runs-on"])
        self.assertNotIn("sylphx-linux-xlarge", plan["runs-on"])
        self.assertIn("timeout-minutes", plan)

        uses_refs = [step["uses"] for step in plan["steps"] if "uses" in step]
        for expected in (
            "SylphxAI/.github/.github/actions/tree-verified-check@main",
            "SylphxAI/.github/.github/actions/ci-range@main",
            "SylphxAI/.github/.github/actions/stack-conformance@main",
            "SylphxAI/.github/.github/actions/workflow-lint@main",
            "SylphxAI/.github/.github/actions/identifiers@main",
            "SylphxAI/.github/.github/actions/chat-senders@main",
        ):
            self.assertIn(expected, uses_refs)

    def test_passes_own_workflow_lint_contract(self):
        import importlib.util
        import sys

        spec = importlib.util.spec_from_file_location(
            "workflow_contract_app_fast", ROOT / ".github/actions/workflow-lint/contract.py"
        )
        contract = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(ROOT / ".github/actions/workflow-lint"))
        spec.loader.exec_module(contract)
        self.assertEqual(contract.scan_workflow(".github/workflows/app-fast-ci.yml", self.raw), [])

    def test_stack_base_fallback_resolution(self):
        steps = self.doc["jobs"]["plan"]["steps"]
        base_step = next(s for s in steps if s.get("id") == "stack_base")
        stack_step = next(s for s in steps if s.get("uses") == "SylphxAI/.github/.github/actions/stack-conformance@main")
        self.assertEqual(stack_step["with"]["base"], "${{ steps.stack_base.outputs.base }}")

        script = base_step["run"]
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp) / "repo"
            repo.mkdir()
            git = lambda *args: subprocess.run(
                ["git", "-C", str(repo), *args], check=True, text=True, capture_output=True
            ).stdout.strip()
            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.com")

            def commit(name):
                (repo / f"{name}.txt").write_text(name + "\n", encoding="utf-8")
                git("add", ".")
                git("commit", "-q", "-m", name)
                return git("rev-parse", "HEAD")

            def run_step(range_base="", event_name="push", event_payload=None):
                out_file = pathlib.Path(tmp) / "gh_output.txt"
                out_file.write_text("", encoding="utf-8")
                env = os.environ.copy()
                env["RANGE_BASE"] = range_base
                env["EVENT_NAME"] = event_name
                env["GITHUB_OUTPUT"] = str(out_file)
                if event_payload is not None:
                    ev_file = pathlib.Path(tmp) / "event.json"
                    ev_file.write_text(json.dumps(event_payload), encoding="utf-8")
                    env["GITHUB_EVENT_PATH"] = str(ev_file)
                else:
                    env.pop("GITHUB_EVENT_PATH", None)
                subprocess.run(["bash", "-c", script], cwd=repo, env=env, check=True)
                lines = dict(line.split("=", 1) for line in out_file.read_text(encoding="utf-8").splitlines() if "=" in line)
                return lines["base"]

            # 1. Single root commit with all-zero push before -> empty base (no crash).
            c1 = commit("c1")
            self.assertEqual(run_step("", "push", {"before": "0" * 40}), "")

            c2 = commit("c2")
            c3 = commit("c3")
            # 2. Explicit ci-range base is preserved verbatim.
            self.assertEqual(run_step(c1, "pull_request"), c1)
            # 3. Push without verify.yml base uses multi-commit event.before.
            self.assertEqual(run_step("", "push", {"before": c1}), c1)
            # 4. workflow_dispatch or missing/invalid push before falls back to HEAD~1.
            self.assertEqual(run_step("", "workflow_dispatch", {}), c2)
            self.assertEqual(run_step("", "push", {"before": "deadbeef" * 5}), c2)
            self.assertNotEqual(c3, c2)


if __name__ == "__main__":
    unittest.main()
